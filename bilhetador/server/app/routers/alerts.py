"""Alertas: lista ao vivo, destinatários de e-mail, teste e verificação manual."""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import AlertRecipient
from app.schemas import RecipientIn, RecipientUpdate
from app.security import Principal, audit, current_principal, require
from app.services import alerts as svc
from app.services.mailer import Alert, smtp_configured

router = APIRouter(prefix="/api/v1/alerts", tags=["alertas"])


def _recipient(r: AlertRecipient) -> dict:
    return {"id": r.id, "email": r.email, "name": r.name, "active": r.active,
            "topics": [t for t in r.topics.split(",") if t]}


@router.get("")
def current_alerts(db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> dict:
    settings = get_settings()
    items = svc.evaluate(db, settings)
    order = {"critico": 0, "atencao": 1}
    items.sort(key=lambda a: (order[a.severity], a.topic, a.title))
    return {
        "smtp_configured": smtp_configured(settings),
        "smtp_host": settings.smtp_host,
        "thresholds": {"warn": settings.alert_supply_warn_pct, "crit": settings.alert_supply_crit_pct},
        "critical": sum(a.severity == "critico" for a in items),
        "warning": sum(a.severity == "atencao" for a in items),
        "alerts": [{"key": a.key, "topic": a.topic, "severity": a.severity, "title": a.title,
                    "detail": a.detail, "lines": a.lines} for a in items],
    }


@router.post("/run")
def run_now(db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_alertas"))) -> dict:
    result = svc.run_alerts(db, get_settings(), force=True)
    audit(db, admin, "alertas_verificados", str(result))
    db.commit()
    return result


@router.post("/test")
def send_test(body: dict | None = None, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_alertas"))) -> dict:
    settings = get_settings()
    if not smtp_configured(settings):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "SMTP não configurado (BILHETADOR_SMTP_HOST).")
    email = (body or {}).get("email")
    targets = [email] if email else [r.email for r in db.scalars(select(AlertRecipient).where(AlertRecipient.active.is_(True)))]
    if not targets:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cadastre um destinatário ou informe um e-mail.")
    sample = [
        Alert("t1", "insumos", "critico", "Toner Preto em 3% — RECEPCAO-01", "Toner · Recepção térreo. Providencie a troca."),
        Alert("t2", "estoque", "atencao", "Estoque de Toner HP 26A: 2 un", "Mínimo configurado: 3 un. Reponha para evitar falta."),
        Alert("t3", "cotas", "atencao", "2 usuário(s) acima da cota mensal", "Cota de páginas excedida no mês.",
              ["Colaborador 0012: 540 de 500 páginas", "Colaborador 0430: 512 de 500 páginas"]),
    ]
    failures = []
    for target in targets:
        try:
            svc.send_to(settings, target, sample, "Este é um e-mail de teste. Os alertas abaixo são exemplos.")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{target}: {type(exc).__name__}")
    audit(db, admin, "alerta_teste", f"{len(targets)} destinatário(s)")
    db.commit()
    if failures:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Falha no envio: " + "; ".join(failures))
    return {"sent": len(targets)}


@router.get("/recipients")
def list_recipients(db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> list[dict]:
    return [_recipient(r) for r in db.scalars(select(AlertRecipient).order_by(AlertRecipient.email))]


@router.post("/recipients", status_code=201)
def add_recipient(body: RecipientIn, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_alertas"))) -> dict:
    r = AlertRecipient(email=body.email.strip().lower(), name=body.name, topics=",".join(body.topics), active=body.active)
    db.add(r)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "E-mail já cadastrado") from None
    audit(db, admin, "destinatario_criado", r.email)
    db.commit()
    return _recipient(r)


@router.patch("/recipients/{rid}")
def update_recipient(rid: int, body: RecipientUpdate, db: Session = Depends(get_db),
                     admin: Principal = Depends(require("gerir_alertas"))) -> dict:
    r = db.get(AlertRecipient, rid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Destinatário não encontrado")
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes:
        r.name = changes["name"]
    if changes.get("topics") is not None:
        r.topics = ",".join(changes["topics"])
    if changes.get("active") is not None:
        r.active = changes["active"]
    audit(db, admin, "destinatario_alterado", f"{r.email}: {changes}")
    db.commit()
    return _recipient(r)


@router.delete("/recipients/{rid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_recipient(rid: int, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_alertas"))):
    r = db.get(AlertRecipient, rid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Destinatário não encontrado")
    audit(db, admin, "destinatario_excluido", r.email)
    db.delete(r)
    db.commit()
