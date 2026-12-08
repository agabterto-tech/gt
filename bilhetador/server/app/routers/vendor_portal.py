"""Portal do fornecedor: logins por sede, equipamentos vinculados, ordens de serviço e leituras."""
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import PortalAccount, PortalEquipment, PortalOrder, Printer, ServiceTicket, Vendor
from app.security import Principal, audit, current_principal, require
from app.services import futura
from app.services import vendor_portal as svc

router = APIRouter(prefix="/api/v1/vendor-portal", tags=["portal do fornecedor"])


class AccountIn(BaseModel):
    label: str = Field(min_length=2, max_length=128)
    vendor_id: int | None = None
    base_url: str = Field(default=futura.DEFAULT_BASE, max_length=255, pattern=r"^https://[\w.-]+(:\d+)?/?$")
    username: str = Field(min_length=1, max_length=255)
    password: str | None = Field(default=None, max_length=255)  # vazio na edição = mantém a atual
    requester_email: str | None = Field(default=None, max_length=255, pattern=r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")
    active: bool = True


class BulkIn(BaseModel):
    text: str = Field(min_length=3, max_length=20_000)
    vendor_id: int | None = None
    base_url: str = Field(default=futura.DEFAULT_BASE, max_length=255, pattern=r"^https://[\w.-]+(:\d+)?/?$")
    requester_email: str | None = Field(default=None, max_length=255, pattern=r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")
    dry_run: bool = False


class LinkIn(BaseModel):
    printer_id: int | None = None
    automatic: bool = False  # volta a vincular pelo nº de série


class ReadingIn(BaseModel):
    pb: int = Field(default=0, ge=0, le=99_999_999)
    mono: int = Field(default=0, ge=0, le=99_999_999)
    cor: int = Field(default=0, ge=0, le=99_999_999)
    scanpb: int = Field(default=0, ge=0, le=99_999_999)
    scancor: int = Field(default=0, ge=0, le=99_999_999)


def _get_account(db: Session, aid: int) -> PortalAccount:
    acc = db.get(PortalAccount, aid)
    if acc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Login do portal não encontrado")
    return acc


@router.get("/accounts")
def list_accounts(db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> list[dict]:
    return [svc.account_out(db, a) for a in db.scalars(select(PortalAccount).order_by(PortalAccount.label))]


def _save(db: Session, acc: PortalAccount, body: AccountIn, who: Principal) -> dict:
    if body.vendor_id and db.get(Vendor, body.vendor_id) is None:
        raise HTTPException(422, "Fornecedor não encontrado")
    acc.label, acc.vendor_id, acc.base_url = body.label.strip(), body.vendor_id, body.base_url.rstrip("/")
    acc.username, acc.active = body.username.strip(), body.active
    acc.requester_email = body.requester_email.strip().lower() if body.requester_email else None
    if body.password:
        acc.password_enc = svc.encrypt(get_settings(), body.password)
    if not acc.password_enc:
        raise HTTPException(422, "Informe a senha do portal")
    acc.updated_by, acc.updated_at = who.username, datetime.now(UTC)
    db.add(acc)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um login com esse nome de sede") from None
    audit(db, who, "portal_acesso_salvo", f"{acc.label} ({acc.username})")
    db.commit()
    return svc.account_out(db, acc)


@router.post("/accounts", status_code=201)
def create_account(body: AccountIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_impressoras"))) -> dict:
    acc = PortalAccount(password_enc="")
    return _save(db, acc, body, who)


@router.post("/accounts/bulk")
def bulk_accounts(body: BulkIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_impressoras"))) -> dict:
    """Cadastra ou atualiza vários logins de uma vez a partir de uma tabela colada (sede, usuário, senha).

    Atualiza pelo usuário (CNPJ) ou pelo nome da sede. Nunca devolve as senhas.
    """
    if body.vendor_id and db.get(Vendor, body.vendor_id) is None:
        raise HTTPException(422, "Fornecedor não encontrado")
    rows = svc.parse_bulk(body.text)
    if not rows:
        raise HTTPException(422, "Nenhuma linha encontrada")
    settings = get_settings()
    existing = list(db.scalars(select(PortalAccount)))
    by_user = {a.username: a for a in existing}
    by_label = {a.label.casefold(): a for a in existing}
    seen_users, seen_labels, out = set(), set(), []
    now = datetime.now(UTC)
    for r in rows:
        item = {"line": r.line, "label": r.label, "username": r.username, "status": "erro", "message": r.error, "id": None}
        if not r.error and (r.username in seen_users or r.label.casefold() in seen_labels):
            item["message"] = "repetido na lista"
        if item["message"]:
            out.append(item)
            continue
        seen_users.add(r.username)
        seen_labels.add(r.label.casefold())
        acc = by_user.get(r.username) or by_label.get(r.label.casefold())
        clash = by_label.get(r.label.casefold())
        if acc is not None and clash is not None and clash is not acc:
            item["message"] = f"já existe outra sede com o nome {clash.label}"
            out.append(item)
            continue
        item["status"] = "atualizado" if acc else "novo"
        if not body.dry_run:
            if acc is None:
                acc = PortalAccount(active=True)
                db.add(acc)
            acc.label, acc.username = r.label, r.username
            acc.password_enc = svc.encrypt(settings, r.password)
            acc.base_url = body.base_url.rstrip("/")
            acc.vendor_id = body.vendor_id if body.vendor_id is not None else acc.vendor_id
            if body.requester_email:
                acc.requester_email = body.requester_email.strip().lower()
            acc.updated_by, acc.updated_at = who.username, now
            db.flush()
            item["id"] = acc.id
            by_user[acc.username], by_label[acc.label.casefold()] = acc, acc
        out.append(item)
    ok = [i for i in out if i["status"] != "erro"]
    if not body.dry_run and ok:
        audit(db, who, "portal_acesso_salvo", f"Importação em lote: {len(ok)} login(s): " + ", ".join(i["label"] for i in ok)[:900])
        db.commit()
    return {"saved": 0 if body.dry_run else len(ok), "errors": len(out) - len(ok), "rows": out}


@router.put("/accounts/{aid}")
def update_account(aid: int, body: AccountIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_impressoras"))) -> dict:
    return _save(db, _get_account(db, aid), body, who)


@router.delete("/accounts/{aid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(aid: int, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_impressoras"))):
    acc = _get_account(db, aid)
    db.execute(delete(PortalEquipment).where(PortalEquipment.account_id == aid))
    db.execute(delete(PortalOrder).where(PortalOrder.account_id == aid))
    audit(db, who, "portal_acesso_excluido", acc.label)
    db.delete(acc)
    db.commit()


@router.post("/accounts/{aid}/sync")
def sync_account(aid: int, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_impressoras"))) -> dict:
    acc = _get_account(db, aid)
    result = svc.sync(db, acc)
    audit(db, who, "portal_sincronizado", f"{acc.label}: {result}")
    db.commit()
    return svc.account_out(db, acc)


@router.get("/equipment")
def list_equipment(account_id: int | None = None, db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> list[dict]:
    stmt = select(PortalEquipment).where(PortalEquipment.gone.is_(False)).order_by(PortalEquipment.location, PortalEquipment.serial)
    if account_id:
        stmt = stmt.where(PortalEquipment.account_id == account_id)
    accs = {a.id: a for a in db.scalars(select(PortalAccount))}
    printers = {p.id: p for p in db.scalars(select(Printer))}
    out = []
    for e in db.scalars(stmt):
        p = printers.get(e.printer_id) if e.printer_id else None
        a = accs.get(e.account_id)
        out.append({"id": e.id, "account_id": e.account_id, "account": a.label if a else None, "remote_id": e.remote_id,
                    "serial": e.serial, "brand": e.brand, "model": e.model, "location": e.location,
                    "asset_tag": e.asset_tag, "is_color": e.is_color,
                    "printer_id": e.printer_id, "printer": p.name if p else None, "link_manual": e.link_manual,
                    "seen_at": e.seen_at,
                    "url": f"{a.base_url}/cliente/multifuncionais_toners.php?id={e.remote_id}" if a else None})
    return out


@router.patch("/equipment/{eid}")
def link_equipment(eid: int, body: LinkIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_impressoras"))) -> dict:
    e = db.get(PortalEquipment, eid)
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Equipamento não encontrado")
    acc = db.get(PortalAccount, e.account_id)
    if body.automatic:
        e.link_manual = False
        svc._link_printers(db, acc, [e])
    else:
        p = db.get(Printer, body.printer_id) if body.printer_id else None
        if body.printer_id and p is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Impressora não encontrada")
        e.printer_id, e.link_manual = (p.id if p else None), True
        if p:
            svc.fill_printer(p, e, acc)
    p = db.get(Printer, e.printer_id) if e.printer_id else None
    audit(db, who, "portal_vinculo", f"N/S {e.serial} → {p.name if p else 'sem impressora'}")
    db.commit()
    return {"id": e.id, "printer_id": e.printer_id, "printer": p.name if p else None, "link_manual": e.link_manual}


@router.post("/equipment/{eid}/reading")
def send_reading(eid: int, body: ReadingIn, db: Session = Depends(get_db), who: Principal = Depends(require("abrir_chamados"))) -> dict:
    e = db.get(PortalEquipment, eid)
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Equipamento não encontrado")
    try:
        msg = svc.send_reading(db, e, body.model_dump())
    except futura.PortalError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Portal: {exc}") from None
    audit(db, who, "portal_leitura", f"N/S {e.serial}: {body.model_dump()}")
    db.commit()
    return {"message": msg}


@router.get("/orders")
def list_orders(account_id: int | None = None, printer_id: int | None = None, days: int = Query(180, ge=0, le=3650),
                db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> list[dict]:
    stmt = select(PortalOrder).order_by(PortalOrder.number.desc())
    if account_id:
        stmt = stmt.where(PortalOrder.account_id == account_id)
    if printer_id:
        stmt = stmt.where(PortalOrder.printer_id == printer_id)
    if days:
        stmt = stmt.where(PortalOrder.created_at >= datetime.now(UTC) - timedelta(days=days))
    accs = {a.id: a for a in db.scalars(select(PortalAccount))}
    printers = {p.id: p.name for p in db.scalars(select(Printer))}
    rows = db.scalars(stmt.limit(500)).all()
    tickets = {t.id: t for t in db.scalars(select(ServiceTicket).where(ServiceTicket.id.in_([r.ticket_id for r in rows if r.ticket_id])))}
    from app.services.tickets import protocol

    out = []
    for o in rows:
        a = accs.get(o.account_id)
        t = tickets.get(o.ticket_id) if o.ticket_id else None
        out.append({"id": o.id, "number": o.number, "status": o.status, "status_label": svc.ORDER_LABEL.get(o.status, o.status_text),
                    "status_text": o.status_text, "created_at": o.created_at, "model": o.model, "location": o.location,
                    "account": a.label if a else None, "printer_id": o.printer_id, "printer": printers.get(o.printer_id),
                    "ticket_id": o.ticket_id, "ticket": protocol(t) if t else None,
                    "url": f"{a.base_url}/cliente/ordem.php?id={o.number}&mult={o.equipment_remote_id}" if a and o.equipment_remote_id else None})
    return out
