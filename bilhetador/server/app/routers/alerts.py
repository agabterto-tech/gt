"""Alertas: lista ao vivo, destinatários de e-mail, teste e verificação manual."""
import re
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import AlertConfig, AlertDelivery, AlertIncident, AlertRecipient, AlertState
from app.schemas import AlertConfigIn, RecipientBulkIn, RecipientIn, RecipientUpdate
from app.security import Principal, audit, current_principal, require
from app.services import alert_config
from app.services import alerts as svc
from app.services.exporter import Col, export
from app.services import smtp as smtp_svc
from app.services.mailer import Alert, smtp_configured

router = APIRouter(prefix="/api/v1/alerts", tags=["alertas"])


def _recipient(r: AlertRecipient) -> dict:
    return {"id": r.id, "email": r.email, "name": r.name, "active": r.active,
            "topics": [t for t in r.topics.split(",") if t], "min_severity": r.min_severity or "atencao",
            "days": [int(d) for d in (r.days or "").split(",") if d.strip().isdigit()],
            "hour_start": r.hour_start if r.hour_start is not None else 0,
            "hour_end": r.hour_end if r.hour_end is not None else 24,
            "critical_anytime": bool(r.critical_anytime)}


def _apply_schedule(r: AlertRecipient, data: dict) -> None:
    if data.get("min_severity") is not None:
        r.min_severity = data["min_severity"]
    if data.get("days") is not None:
        days = sorted({d for d in data["days"] if 0 <= d <= 6})
        if not days:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Escolha ao menos um dia")
        r.days = ",".join(map(str, days))
    if data.get("hour_start") is not None:
        r.hour_start = data["hour_start"]
    if data.get("hour_end") is not None:
        r.hour_end = data["hour_end"]
    if data.get("critical_anytime") is not None:
        r.critical_anytime = data["critical_anytime"]


@router.get("")
def current_alerts(db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> dict:
    settings = get_settings()
    items = svc.evaluate(db, settings)
    states = {st.key: st for st in db.scalars(select(AlertState))}
    order = {"critico": 0, "atencao": 1}
    items.sort(key=lambda a: (order[a.severity], a.topic, a.title))
    cfg = smtp_svc.effective(settings)
    rules = alert_config.current(settings)
    return {
        "smtp_configured": cfg is not None,
        "smtp_host": cfg.host if cfg else None,
        "smtp_source": cfg.source if cfg else None,
        "thresholds": {"warn": rules.supply_warn_pct, "crit": rules.supply_crit_pct},
        "rules": {"interval_minutes": rules.interval_minutes, "reminder_hours": rules.reminder_hours, "source": rules.source},
        "critical": sum(a.severity == "critico" for a in items),
        "warning": sum(a.severity == "atencao" for a in items),
        "acknowledged": sum(1 for a in items if (st := states.get(a.key)) and st.acknowledged_at),
        "resolved_7d": db.scalar(select(func.count()).select_from(AlertIncident).where(
            AlertIncident.resolved_at >= datetime.now(UTC) - timedelta(days=7))) or 0,
        "alerts": [_alert_out(a, states.get(a.key)) for a in items],
    }


def _alert_out(a: Alert, st: AlertState | None) -> dict:
    return {"key": a.key, "topic": a.topic, "topic_label": TOPIC_LABELS.get(a.topic, a.topic), "severity": a.severity,
            "title": a.title, "detail": a.detail, "lines": a.lines, "action": a.action, "ref_kind": a.ref_kind,
            "ref_id": a.ref_id, "first_seen": st.first_seen if st else None, "last_sent": st.last_sent if st else None,
            "notify_count": (st.notify_count or 0) if st else 0, "incident_id": st.incident_id if st else None,
            "acknowledged_by": st.acknowledged_by if st else None, "acknowledged_at": st.acknowledged_at if st else None,
            "ack_comment": st.ack_comment if st else None}


TOPIC_LABELS = {"insumos": "Toner nas impressoras", "estoque": "Estoque", "cotas": "Cotas",
                "servidores": "Servidores de impressão", "impressoras": "Falhas de impressora"}


class AckIn(BaseModel):
    key: str = Field(min_length=1, max_length=190)
    comment: str | None = Field(default=None, max_length=255)


@router.post("/ack")
def acknowledge(body: AckIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_alertas"))) -> dict:
    """Reconhecer: alguém está tratando. Suspende lembretes por e-mail até piorar ou resolver."""
    current = {a.key: a for a in svc.evaluate(db, get_settings())}
    a = current.get(body.key)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Esse alerta não está mais ativo")
    st = db.get(AlertState, body.key)
    now = datetime.now(UTC)
    if st is None:   # verificação automática ainda não rodou: abre a ocorrência agora
        inc = AlertIncident(key=a.key, topic=a.topic, severity=a.severity, title=a.title[:255],
                            detail=(a.detail or "")[:512] or None, ref_kind=a.ref_kind, ref_id=a.ref_id, opened_at=now)
        db.add(inc)
        db.flush()
        st = AlertState(key=a.key, severity=a.severity, first_seen=now, incident_id=inc.id, notify_count=0)
        db.add(st)
    st.acknowledged_by, st.acknowledged_at = who.username, now
    st.ack_comment = (body.comment or "").strip() or None
    inc = db.get(AlertIncident, st.incident_id) if st.incident_id else None
    if inc is not None:
        inc.acknowledged_by, inc.acknowledged_at, inc.ack_comment = st.acknowledged_by, now, st.ack_comment
    audit(db, who, "alerta_reconhecido", f"{a.title}" + (f": {st.ack_comment}" if st.ack_comment else ""))
    db.commit()
    return _alert_out(a, st)


@router.delete("/ack")
def unacknowledge(key: str = Query(..., max_length=190), db: Session = Depends(get_db),
                  who: Principal = Depends(require("gerir_alertas"))) -> dict:
    st = db.get(AlertState, key)
    if st is None or st.acknowledged_at is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Alerta não reconhecido")
    st.acknowledged_by = st.acknowledged_at = st.ack_comment = None
    inc = db.get(AlertIncident, st.incident_id) if st.incident_id else None
    if inc is not None:
        inc.acknowledged_by = inc.acknowledged_at = inc.ack_comment = None
    audit(db, who, "alerta_reconhecido", f"{key}: reconhecimento desfeito")
    db.commit()
    return {"key": key}


def _history_query(days: int, topic: str | None, severity: str | None, state: str | None, q: str | None,
                   ref_kind: str | None = None, ref_id: int | None = None):
    stmt = select(AlertIncident).where(AlertIncident.opened_at >= datetime.now(UTC) - timedelta(days=days))
    if topic:
        stmt = stmt.where(AlertIncident.topic == topic)
    if severity:
        stmt = stmt.where(AlertIncident.severity == severity)
    if state == "open":
        stmt = stmt.where(AlertIncident.resolved_at.is_(None))
    elif state == "resolved":
        stmt = stmt.where(AlertIncident.resolved_at.is_not(None))
    if q:
        stmt = stmt.where(AlertIncident.title.ilike(f"%{q}%"))
    if ref_kind and ref_id:
        stmt = stmt.where(AlertIncident.ref_kind == ref_kind, AlertIncident.ref_id == ref_id)
    return stmt.order_by(AlertIncident.opened_at.desc())


def incident_out(i: AlertIncident) -> dict:
    end = i.resolved_at or datetime.now(UTC)
    opened = i.opened_at if i.opened_at.tzinfo else i.opened_at.replace(tzinfo=UTC)
    end = end if end.tzinfo else end.replace(tzinfo=UTC)
    return {"id": i.id, "key": i.key, "topic": i.topic, "topic_label": TOPIC_LABELS.get(i.topic, i.topic),
            "severity": i.severity, "title": i.title, "detail": i.detail, "ref_kind": i.ref_kind, "ref_id": i.ref_id,
            "opened_at": i.opened_at, "resolved_at": i.resolved_at, "duration_min": int((end - opened).total_seconds() // 60),
            "acknowledged_by": i.acknowledged_by, "acknowledged_at": i.acknowledged_at, "ack_comment": i.ack_comment,
            "notify_count": i.notify_count}


@router.get("/history")
def history(days: int = Query(30, ge=1, le=400), topic: str | None = Query(None, max_length=16),
            severity: str | None = Query(None, pattern="^(critico|atencao)$"), state: str | None = Query(None, pattern="^(open|resolved)$"),
            q: str | None = Query(None, max_length=100), ref_kind: str | None = Query(None, max_length=16), ref_id: int | None = None,
            limit: int = Query(300, ge=1, le=2000), db: Session = Depends(get_db),
            _: Principal = Depends(current_principal)) -> list[dict]:
    rows = db.scalars(_history_query(days, topic, severity, state, q, ref_kind, ref_id).limit(limit)).all()
    return [incident_out(i) for i in rows]


def _dur(m: int) -> str:
    return f"{m // 1440}d {m % 1440 // 60}h" if m >= 1440 else f"{m // 60}h {m % 60}min" if m >= 60 else f"{m} min"


@router.get("/history/export")
def export_history(fmt: str = Query("pdf", pattern="^(csv|xlsx|pdf)$"), days: int = Query(30, ge=1, le=400),
                   topic: str | None = Query(None, max_length=16), severity: str | None = Query(None, pattern="^(critico|atencao)$"),
                   state: str | None = Query(None, pattern="^(open|resolved)$"), q: str | None = Query(None, max_length=100),
                   db: Session = Depends(get_db), who: Principal = Depends(current_principal)):
    rows = [incident_out(i) for i in db.scalars(_history_query(days, topic, severity, state, q).limit(20_000))]
    sev = {"critico": "Crítico", "atencao": "Atenção"}
    resolved = [r for r in rows if r["resolved_at"]]
    mttr = sum(r["duration_min"] for r in resolved) // len(resolved) if resolved else 0
    acked = [r for r in rows if r["acknowledged_at"]]
    summary = [("Ocorrências", str(len(rows))), ("Críticas", str(sum(r["severity"] == "critico" for r in rows))),
               ("Em aberto", str(len(rows) - len(resolved))), ("Tempo médio até resolver", _dur(mttr) if resolved else "-"),
               ("Reconhecidas", str(len(acked)))]
    filters = {k: v for k, v in {"Período": f"últimos {days} dias", "Tipo": TOPIC_LABELS.get(topic or "", None),
               "Gravidade": sev.get(severity or ""), "Situação": {"open": "Em aberto", "resolved": "Resolvidas"}.get(state or ""),
               "Texto": q}.items() if v}
    data = [[r["opened_at"], sev.get(r["severity"], r["severity"]), r["topic_label"], r["title"], r["resolved_at"],
             _dur(r["duration_min"]), r["acknowledged_by"] or "", r["ack_comment"] or ""] for r in rows]
    cols = [Col("Aberta em", "datetime", 1.2), Col("Gravidade", width=0.7), Col("Tipo", width=1), Col("Ocorrência", width=2.6),
            Col("Resolvida em", "datetime", 1.2), Col("Duração", width=0.7), Col("Reconhecida por", width=0.9),
            Col("Comentário", width=1.6)]
    return export(fmt, filename=f"ocorrencias-{days}d", title="Histórico de alertas e falhas", cols=cols, rows=data,
                  filters=filters, author=who.username, summary=summary)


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
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "SMTP não configurado. Use o botão Configurar SMTP.")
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
            failures.append(f"{target}: {smtp_svc.explain(exc)}")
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
    _apply_schedule(r, body.model_dump())
    db.add(r)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "E-mail já cadastrado") from None
    audit(db, admin, "destinatario_criado", r.email)
    db.commit()
    return _recipient(r)


EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


@router.post("/recipients/bulk", status_code=201)
def add_recipients_bulk(body: RecipientBulkIn, db: Session = Depends(get_db),
                        admin: Principal = Depends(require("gerir_alertas"))) -> dict:
    """Cadastra vários e-mails de uma vez com os mesmos assuntos e horário; ignora os já cadastrados."""
    emails = list(dict.fromkeys(e.strip().lower() for e in re.split(r"[,;\s]+", body.emails) if e.strip()))
    invalid = [e for e in emails if not EMAIL_RE.match(e) or len(e) > 255]
    if invalid:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"E-mail inválido: {', '.join(invalid[:5])}")
    if not emails or len(emails) > 200:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Informe de 1 a 200 e-mails")
    existing = set(db.scalars(select(AlertRecipient.email).where(AlertRecipient.email.in_(emails))))
    created = []
    for e in emails:
        if e in existing:
            continue
        r = AlertRecipient(email=e, name=None, topics=",".join(body.topics), active=body.active)
        _apply_schedule(r, body.model_dump())
        db.add(r)
        created.append(e)
    audit(db, admin, "destinatario_criado", f"{len(created)} em lote: {', '.join(created)[:400]}")
    db.commit()
    return {"created": created, "skipped": sorted(existing)}


@router.get("/config")
def get_config(_: Principal = Depends(current_principal)) -> dict:
    r = alert_config.current()
    return {"interval_minutes": r.interval_minutes, "reminder_hours": r.reminder_hours,
            "supply_warn_pct": r.supply_warn_pct, "supply_crit_pct": r.supply_crit_pct, "source": r.source}


@router.put("/config")
def save_config(body: AlertConfigIn, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_alertas"))) -> dict:
    if body.supply_crit_pct >= body.supply_warn_pct:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "O limite crítico precisa ser menor que o de atenção")
    row = db.get(AlertConfig, 1) or AlertConfig(id=1)
    row.interval_minutes, row.reminder_hours = body.interval_minutes, body.reminder_hours
    row.supply_warn_pct, row.supply_crit_pct = body.supply_warn_pct, body.supply_crit_pct
    row.updated_by, row.updated_at = admin.username, datetime.now(UTC)
    db.add(row)
    audit(db, admin, "regras_alerta_alteradas", body.model_dump_json())
    db.commit()
    alert_config.invalidate()
    return get_config(admin)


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
    _apply_schedule(r, changes)
    audit(db, admin, "destinatario_alterado", f"{r.email}: {changes}")
    db.commit()
    return _recipient(r)


@router.delete("/recipients/{rid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_recipient(rid: int, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_alertas"))):
    r = db.get(AlertRecipient, rid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Destinatário não encontrado")
    audit(db, admin, "destinatario_excluido", r.email)
    db.execute(delete(AlertDelivery).where(AlertDelivery.recipient_id == r.id))
    db.delete(r)
    db.commit()
