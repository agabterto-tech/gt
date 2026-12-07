"""Chamados de manutenção, pedidos de insumo e fornecedores."""
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Printer, ServiceTicket, Vendor
from app.security import Principal, audit, current_principal, require
from app.services import tickets as svc
from app.services.exporter import Col, export

router = APIRouter(prefix="/api/v1", tags=["chamados"])


def _emails(v: str | None) -> str | None:
    items = svc.split_emails(v)
    bad = [e for e in items if not svc.EMAIL_RE.match(e)]
    if bad:
        raise ValueError(f"E-mail inválido: {', '.join(bad[:3])}")
    return ", ".join(items) or None


class VendorIn(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    support_email: str | None = Field(default=None, max_length=255)
    cc_emails: str | None = Field(default=None, max_length=512)
    phone: str | None = Field(default=None, max_length=64)
    portal_url: str | None = Field(default=None, max_length=255, pattern=r"^https?://\S+$")
    contract: str | None = Field(default=None, max_length=128)
    sla_hours: int | None = Field(default=None, ge=1, le=720)
    notes: str | None = Field(default=None, max_length=512)
    active: bool = True

    @field_validator("support_email")
    @classmethod
    def _one(cls, v):
        if v and not svc.EMAIL_RE.match(v.strip()):
            raise ValueError("E-mail inválido")
        return v.strip().lower() if v else None

    @field_validator("cc_emails")
    @classmethod
    def _many(cls, v):
        return _emails(v)


class TicketIn(BaseModel):
    kind: Literal["manutencao", "insumo"]
    printer_id: int | None = None
    vendor_id: int | None = None
    priority: Literal["normal", "urgente"] = "normal"
    title: str = Field(min_length=3, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    supply_name: str | None = Field(default=None, max_length=128)
    quantity: int | None = Field(default=None, ge=1, le=999)
    contact_name: str | None = Field(default=None, max_length=128)
    contact_phone: str | None = Field(default=None, max_length=64)
    cc: str | None = Field(default=None, max_length=512)
    alert_key: str | None = Field(default=None, max_length=190)
    meter: int | None = Field(default=None, ge=1, le=999_999)
    error_code: str | None = Field(default=None, max_length=40)
    send_email: bool = True

    @field_validator("cc")
    @classmethod
    def _cc(cls, v):
        return _emails(v)


class TicketUpdate(BaseModel):
    status: Literal["aberto", "enviado", "em_atendimento", "resolvido", "cancelado"] | None = None
    vendor_ref: str | None = Field(default=None, max_length=64)
    comment: str | None = Field(default=None, max_length=1000)


class PortalRetry(BaseModel):
    meter: int | None = Field(default=None, ge=1, le=999_999)


def _vendor_out(v: Vendor, open_count: int = 0) -> dict:
    return {"id": v.id, "name": v.name, "support_email": v.support_email, "cc_emails": v.cc_emails, "phone": v.phone,
            "portal_url": v.portal_url, "contract": v.contract, "sla_hours": v.sla_hours, "notes": v.notes,
            "active": v.active, "open_tickets": open_count}


OPEN = ("aberto", "enviado", "em_atendimento")


# ---------- fornecedores ----------
@router.get("/vendors")
def list_vendors(db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> list[dict]:
    counts = dict(db.execute(select(ServiceTicket.vendor_id, func.count()).where(ServiceTicket.status.in_(OPEN))
                             .group_by(ServiceTicket.vendor_id)).all())
    return [_vendor_out(v, counts.get(v.id, 0)) for v in db.scalars(select(Vendor).order_by(Vendor.name))]


@router.post("/vendors", status_code=201)
def create_vendor(body: VendorIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_impressoras"))) -> dict:
    v = Vendor(**body.model_dump())
    db.add(v)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um fornecedor com esse nome") from None
    audit(db, who, "fornecedor_salvo", v.name)
    db.commit()
    return _vendor_out(v)


@router.put("/vendors/{vid}")
def update_vendor(vid: int, body: VendorIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_impressoras"))) -> dict:
    v = db.get(Vendor, vid)
    if v is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Fornecedor não encontrado")
    for k, val in body.model_dump().items():
        setattr(v, k, val)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um fornecedor com esse nome") from None
    audit(db, who, "fornecedor_salvo", v.name)
    db.commit()
    return _vendor_out(v)


@router.delete("/vendors/{vid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_vendor(vid: int, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_impressoras"))):
    v = db.get(Vendor, vid)
    if v is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Fornecedor não encontrado")
    if db.scalar(select(func.count()).select_from(ServiceTicket).where(ServiceTicket.vendor_id == vid)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Fornecedor tem chamados; desative em vez de excluir")
    for p in db.scalars(select(Printer).where(Printer.vendor_id == vid)):
        p.vendor_id = None
    audit(db, who, "fornecedor_excluido", v.name)
    db.delete(v)
    db.commit()


# ---------- chamados ----------
def _filtered(q: str | None, state: str | None, kind: str | None, printer_id: int | None, vendor_id: int | None, days: int):
    stmt = select(ServiceTicket)
    if days:
        stmt = stmt.where(ServiceTicket.opened_at >= datetime.now(UTC) - timedelta(days=days))
    if state == "abertos":
        stmt = stmt.where(ServiceTicket.status.in_(OPEN))
    elif state:
        stmt = stmt.where(ServiceTicket.status == state)
    if kind:
        stmt = stmt.where(ServiceTicket.kind == kind)
    if printer_id:
        stmt = stmt.where(ServiceTicket.printer_id == printer_id)
    if vendor_id:
        stmt = stmt.where(ServiceTicket.vendor_id == vendor_id)
    if q:
        like = f"%{q.strip()}%"
        pids = select(Printer.id).where(or_(Printer.name.ilike(like), Printer.serial_number.ilike(like), Printer.asset_tag.ilike(like)))
        stmt = stmt.where(or_(ServiceTicket.title.ilike(like), ServiceTicket.vendor_ref.ilike(like),
                              ServiceTicket.opened_by.ilike(like), ServiceTicket.printer_id.in_(pids)))
    return stmt.order_by(ServiceTicket.opened_at.desc())


@router.get("/tickets")
def list_tickets(q: str | None = Query(None, max_length=100), state: str | None = Query(None, max_length=20),
                 kind: str | None = Query(None, max_length=12), printer_id: int | None = None, vendor_id: int | None = None,
                 days: int = Query(90, ge=0, le=3650), db: Session = Depends(get_db),
                 _: Principal = Depends(current_principal)) -> dict:
    rows = [svc.out(db, t) for t in db.scalars(_filtered(q, state, kind, printer_id, vendor_id, days).limit(500))]
    closed = [r for r in rows if r["status"] == "resolvido"]
    return {
        "open": sum(r["status"] in OPEN for r in rows),
        "urgent_open": sum(r["status"] in OPEN and r["priority"] == "urgente" for r in rows),
        "sla_breached": sum(r["status"] in OPEN and r["sla_breached"] for r in rows),
        "resolved": len(closed),
        "avg_hours": round(sum(r["hours_open"] for r in closed) / len(closed), 1) if closed else None,
        "tickets": rows,
    }


@router.get("/tickets/export")
def export_tickets(request: Request, fmt: str = Query("xlsx", pattern="^(csv|xlsx|pdf)$"), q: str | None = Query(None, max_length=100),
                   state: str | None = Query(None, max_length=20), kind: str | None = Query(None, max_length=12),
                   printer_id: int | None = None, vendor_id: int | None = None, days: int = Query(90, ge=0, le=3650),
                   db: Session = Depends(get_db), who: Principal = Depends(current_principal)):
    rows = [svc.out(db, t) for t in db.scalars(_filtered(q, state, kind, printer_id, vendor_id, days))]
    cols = [Col("Protocolo"), Col("Tipo"), Col("Impressora", width=1.6), Col("Série"), Col("Assunto", width=2.4),
            Col("Prioridade"), Col("Situação"), Col("Protocolo fornecedor"), Col("Aberto em"), Col("Horas")]
    data = ([r["protocol"], r["kind_label"], r["printer"] or "—", r["serial_number"] or "—", r["title"],
             svc.PRIORITY_LABEL.get(r["priority"]), r["status_label"], r["vendor_ref"] or "—",
             r["opened_at"].astimezone(svc._tz()).strftime("%d/%m/%Y %H:%M"), r["hours_open"]] for r in rows)
    return export(fmt, filename=f"chamados-{date.today()}", title="Chamados e pedidos de insumo", cols=cols, rows=data,
                  filters={"Período": f"últimos {days} dias" if days else "todos"}, author=who.username,
                  summary=[("Chamados", str(len(rows))), ("Em aberto", str(sum(r["status"] in OPEN for r in rows)))])


@router.get("/tickets/{tid}")
def get_ticket(tid: int, db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> dict:
    t = db.get(ServiceTicket, tid)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chamado não encontrado")
    return svc.out(db, t, detail=True)


@router.post("/tickets", status_code=201)
def open_ticket(body: TicketIn, db: Session = Depends(get_db), who: Principal = Depends(require("abrir_chamados"))) -> dict:
    p = db.get(Printer, body.printer_id) if body.printer_id else None
    if body.printer_id and p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Impressora não encontrada")
    vendor_id = body.vendor_id or (p.vendor_id if p else None)
    if vendor_id and db.get(Vendor, vendor_id) is None:
        raise HTTPException(422, "Fornecedor não encontrado")
    if body.kind == "insumo" and not body.supply_name:
        raise HTTPException(422, "Informe qual insumo")
    data = body.model_dump(exclude={"cc", "send_email", "vendor_id"})
    t = ServiceTicket(**data, vendor_id=vendor_id, status="aberto", opened_by=who.username, opened_at=datetime.now(UTC))
    if t.kind == "insumo" and not t.quantity:
        t.quantity = 1
    db.add(t)
    db.flush()
    svc.event(db, t, who.username, "aberto", f"{svc.KIND_LABEL[t.kind]}: {t.title}")
    svc.dispatch(db, t, who.username, email=body.send_email, extra_cc=svc.split_emails(body.cc))
    audit(db, who, "chamado_aberto", f"{svc.protocol(t)} {t.title}"[:500])
    db.commit()
    return svc.out(db, t, detail=True)


@router.patch("/tickets/{tid}")
def update_ticket(tid: int, body: TicketUpdate, db: Session = Depends(get_db), who: Principal = Depends(require("abrir_chamados"))) -> dict:
    t = db.get(ServiceTicket, tid)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chamado não encontrado")
    changes = []
    if body.vendor_ref is not None and body.vendor_ref.strip() != (t.vendor_ref or ""):
        t.vendor_ref = body.vendor_ref.strip() or None
        svc.event(db, t, who.username, "protocolo", f"Protocolo do fornecedor: {t.vendor_ref or '—'}")
        changes.append("protocolo")
    if body.status and body.status != t.status:
        old = t.status
        t.status = body.status
        if body.status == "resolvido":
            t.resolved_at, t.resolved_by = datetime.now(UTC), who.username
        elif old == "resolvido":
            t.resolved_at = t.resolved_by = None
        svc.event(db, t, who.username, "situacao",
                  f"{svc.STATUS_LABEL[old]} → {svc.STATUS_LABEL[body.status]}" + (f": {body.comment}" if body.comment else ""))
        changes.append(body.status)
    elif body.comment:
        svc.event(db, t, who.username, "comentario", body.comment)
        changes.append("comentário")
    if not changes:
        raise HTTPException(422, "Nada para alterar")
    audit(db, who, "chamado_atualizado", f"{svc.protocol(t)}: {', '.join(changes)}")
    db.commit()
    return svc.out(db, t, detail=True)


@router.post("/tickets/{tid}/portal")
def portal_ticket(tid: int, body: PortalRetry, db: Session = Depends(get_db), who: Principal = Depends(require("abrir_chamados"))) -> dict:
    from app.services import vendor_portal

    t = db.get(ServiceTicket, tid)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chamado não encontrado")
    if body.meter:
        t.meter = body.meter
    result = vendor_portal.submit_ticket(db, t, who.username)
    if result is None:
        raise HTTPException(422, "Esta impressora não está ligada a um equipamento do portal, ou o chamado já tem OS")
    audit(db, who, "chamado_reenviado", f"{svc.protocol(t)} (portal): {result.message}"[:500])
    db.commit()
    return svc.out(db, t, detail=True)


@router.post("/tickets/{tid}/send")
def resend_ticket(tid: int, db: Session = Depends(get_db), who: Principal = Depends(require("abrir_chamados"))) -> dict:
    t = db.get(ServiceTicket, tid)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chamado não encontrado")
    result = svc.send(db, t, who.username)
    audit(db, who, "chamado_reenviado", f"{svc.protocol(t)}: {result}"[:500])
    db.commit()
    return svc.out(db, t, detail=True)
