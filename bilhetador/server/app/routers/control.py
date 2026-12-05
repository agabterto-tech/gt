"""Controle de impressão: regras, trabalhos retidos e liberação."""
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import ControlledJob, Department, Printer, PrintRule, User, UserGroup
from app.schemas import RuleIn
from app.security import Principal, any_principal, audit, require
from app.services import control as svc

router = APIRouter(prefix="/api/v1", tags=["controle de impressão"])
SCOPE_MODELS = {"department": Department, "group": UserGroup, "printer": Printer, "user": User}


def _scope_name(db: Session, kind: str, sid: int | None) -> str | None:
    if kind == "all" or sid is None:
        return None
    obj = db.get(SCOPE_MODELS[kind], sid)
    return (getattr(obj, "display_name", None) or getattr(obj, "name", None) or getattr(obj, "username", None)) if obj else None


def _rule_out(db: Session, r: PrintRule) -> dict:
    return {"id": r.id, "name": r.name, "active": r.active, "priority": r.priority, "scope_kind": r.scope_kind,
            "scope_id": r.scope_id, "scope_name": _scope_name(db, r.scope_kind, r.scope_id), "condition": r.condition,
            "condition_label": svc.CONDITION_LABELS[r.condition], "color": r.color, "min_pages": r.min_pages,
            "document_contains": r.document_contains, "outside_hours": r.outside_hours, "action": r.action,
            "action_label": svc.ACTION_LABELS[r.action], "message": r.message, "created_by": r.created_by,
            "created_at": r.created_at}


def _validate(db: Session, body: RuleIn) -> None:
    if body.scope_kind != "all":
        if body.scope_id is None or db.get(SCOPE_MODELS[body.scope_kind], body.scope_id) is None:
            raise HTTPException(422, "Escolha a quem a regra se aplica")


# ---------- regras ----------
@router.get("/control/meta")
def meta(db: Session = Depends(get_db), _: Principal = Depends(require("ver_relatorios"))) -> dict:
    printers = db.execute(select(Printer.control_mode)).scalars().all()
    return {"modes": [{"key": k, "label": v} for k, v in svc.MODE_LABELS.items()],
            "conditions": [{"key": k, "label": v} for k, v in svc.CONDITION_LABELS.items()],
            "actions": [{"key": k, "label": v} for k, v in svc.ACTION_LABELS.items()],
            "statuses": [{"key": k, "label": v} for k, v in svc.STATUS_LABELS.items()],
            "controlled_queues": sum(1 for m in printers if m != "off")}


@router.get("/rules")
def list_rules(db: Session = Depends(get_db), _: Principal = Depends(require("ver_relatorios"))) -> list[dict]:
    return [_rule_out(db, r) for r in db.scalars(select(PrintRule).order_by(PrintRule.priority, PrintRule.id))]


@router.post("/rules", status_code=201)
def create_rule(body: RuleIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_regras"))) -> dict:
    _validate(db, body)
    data = body.model_dump()
    if data["scope_kind"] == "all":
        data["scope_id"] = None
    r = PrintRule(**data, created_by=who.username)
    db.add(r)
    db.flush()
    audit(db, who, "regra_criada", f"{r.name}: {svc.CONDITION_LABELS[r.condition]} -> {svc.ACTION_LABELS[r.action]}")
    db.commit()
    return _rule_out(db, r)


@router.put("/rules/{rid}")
def update_rule(rid: int, body: RuleIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_regras"))) -> dict:
    r = db.get(PrintRule, rid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Regra não encontrada")
    _validate(db, body)
    for k, v in body.model_dump().items():
        setattr(r, k, v)
    if r.scope_kind == "all":
        r.scope_id = None
    audit(db, who, "regra_alterada", f"{r.name} (ativa={r.active})")
    db.commit()
    return _rule_out(db, r)


@router.delete("/rules/{rid}", status_code=204)
def delete_rule(rid: int, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_regras"))) -> Response:
    r = db.get(PrintRule, rid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Regra não encontrada")
    audit(db, who, "regra_excluida", r.name)
    db.delete(r)
    db.commit()
    return Response(status_code=204)


# ---------- trabalhos controlados (gestão) ----------
@router.get("/control/jobs")
def list_controlled(status_: str | None = Query(None, alias="status", max_length=12), q: str | None = Query(None, max_length=100),
                    printer_id: int | None = None, days: int = Query(7, ge=1, le=90), db: Session = Depends(get_db),
                    who: Principal = Depends(require("ver_relatorios"))) -> list[dict]:
    stmt = select(ControlledJob).where(ControlledJob.seen_at >= datetime.now(UTC) - timedelta(days=days))
    if status_:
        stmt = stmt.where(ControlledJob.status == status_)
    if printer_id:
        stmt = stmt.where(ControlledJob.printer_id == printer_id)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(ControlledJob.username.ilike(like) | ControlledJob.document.ilike(like) | ControlledJob.printer_name.ilike(like))
    if who.departments:
        stmt = stmt.join(User, User.id == ControlledJob.user_id).where(User.department_id.in_(who.departments))
    rows = db.scalars(stmt.order_by(ControlledJob.seen_at.desc()).limit(1000)).all()
    docs = who.can("ver_documentos")
    return [svc.job_out(cj) | ({} if docs else {"document": None}) for cj in rows]


def _held(db: Session, jid: int) -> ControlledJob:
    cj = db.get(ControlledJob, jid)
    if cj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Impressão não encontrada")
    if cj.status != "held":
        raise HTTPException(status.HTTP_409_CONFLICT, "Essa impressão não está mais aguardando liberação")
    return cj


@router.post("/control/jobs/{jid}/{op}")
def manage_held(jid: int, op: str, db: Session = Depends(get_db), who: Principal = Depends(require("liberar_impressoes"))) -> dict:
    if op not in ("release", "cancel"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Operação inválida")
    cj = _held(db, jid)
    if who.departments:
        user = db.get(User, cj.user_id) if cj.user_id else None
        if user is None or user.department_id not in who.departments:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Impressão não encontrada")
    svc.decide(cj, op == "release", who.username)
    audit(db, who, "impressao_liberada" if op == "release" else "impressao_cancelada",
          f"{cj.username} em {cj.printer_name}: {cj.pages} pág")
    db.commit()
    return svc.job_out(cj)


# ---------- portal: minhas impressões retidas ----------
@router.get("/me/held")
def my_held(db: Session = Depends(get_db), who: Principal = Depends(any_principal)) -> list[dict]:
    since = datetime.now(UTC) - timedelta(days=7)
    rows = db.scalars(select(ControlledJob).where(ControlledJob.username == who.username.lower(), ControlledJob.seen_at >= since,
                                                  ControlledJob.status.in_(("held", "denied", "released", "cancelled", "expired")))
                      .order_by(ControlledJob.seen_at.desc()).limit(50)).all()
    return [svc.job_out(cj) for cj in rows]


@router.post("/me/held/{jid}/{op}")
def my_release(jid: int, op: str, db: Session = Depends(get_db), who: Principal = Depends(any_principal)) -> dict:
    if op not in ("release", "cancel"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Operação inválida")
    cj = _held(db, jid)
    if cj.username != who.username.lower():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Impressão não encontrada")
    svc.decide(cj, op == "release", who.username)
    audit(db, who, "impressao_liberada" if op == "release" else "impressao_cancelada",
          f"{cj.username} em {cj.printer_name}: {cj.pages} pág (pelo próprio usuário)")
    db.commit()
    return svc.job_out(cj)
