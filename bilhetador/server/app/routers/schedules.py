"""Cadastro de relatórios agendados por e-mail."""
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import ScheduledReport
from app.schemas import ScheduleIn, ScheduleUpdate
from app.security import Principal, audit, require
from app.services import schedules as svc
from app.services.periods import today_local

router = APIRouter(prefix="/api/v1/schedules", tags=["relatórios agendados"])
EMAIL_MAX = 254


def _emails(items: list[str]) -> str:
    clean = []
    for e in items:
        e = e.strip().lower()
        if not e or len(e) > EMAIL_MAX or "@" not in e or " " in e or "," in e:
            raise HTTPException(422, f"E-mail inválido: {e or '(vazio)'}")
        if e not in clean:
            clean.append(e)
    return ",".join(clean)


def _out(r: ScheduledReport) -> dict:
    start, end = svc.period_for(r.frequency, today_local())
    return {"id": r.id, "name": r.name, "kind": r.kind, "kind_label": svc.KIND_LABELS.get(r.kind, r.kind),
            "fmt": r.fmt, "frequency": r.frequency, "frequency_label": svc.FREQ_LABELS.get(r.frequency),
            "recipients": [x for x in r.recipients.split(",") if x], "filters": json.loads(r.filters or "{}"),
            "active": r.active, "created_by": r.created_by, "created_at": r.created_at, "last_sent_at": r.last_sent_at,
            "last_status": r.last_status, "next_period": {"start": start, "end": end}}


def _get(db: Session, sid: int) -> ScheduledReport:
    r = db.get(ScheduledReport, sid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Agendamento não encontrado")
    return r


def _filters(f: dict) -> str:
    data = json.dumps({k: v for k, v in f.items() if v not in (None, "")}, ensure_ascii=False)
    if len(data) > 1024:
        raise HTTPException(422, "Filtros grandes demais")
    return data


@router.get("")
def list_schedules(db: Session = Depends(get_db), _: Principal = Depends(require("agendar_relatorios"))) -> list[dict]:
    return [_out(r) for r in db.scalars(select(ScheduledReport).order_by(ScheduledReport.name))]


@router.post("", status_code=201)
def create_schedule(body: ScheduleIn, db: Session = Depends(get_db),
                    who: Principal = Depends(require("agendar_relatorios"))) -> dict:
    if body.kind == "audit" and not who.can("ver_auditoria"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sem permissão para agendar relatórios de auditoria")
    r = ScheduledReport(name=body.name.strip(), kind=body.kind, fmt=body.fmt, frequency=body.frequency,
                        recipients=_emails(body.recipients), filters=_filters(body.filters), active=body.active,
                        created_by=who.username, last_sent_at=datetime.now(UTC))
    db.add(r)
    db.flush()
    audit(db, who, "agendamento_criado", f"{r.name} ({r.kind}, {r.frequency}) para {r.recipients}")
    db.commit()
    return _out(r)


@router.patch("/{sid}")
def update_schedule(sid: int, body: ScheduleUpdate, db: Session = Depends(get_db),
                    who: Principal = Depends(require("agendar_relatorios"))) -> dict:
    r = _get(db, sid)
    data = body.model_dump(exclude_unset=True)
    if "recipients" in data:
        r.recipients = _emails(data.pop("recipients"))
    if "filters" in data:
        r.filters = _filters(data.pop("filters"))
    for k, v in data.items():
        setattr(r, k, v.strip() if isinstance(v, str) and k == "name" else v)
    audit(db, who, "agendamento_alterado", r.name)
    db.commit()
    return _out(r)


@router.delete("/{sid}", status_code=204)
def delete_schedule(sid: int, db: Session = Depends(get_db),
                    who: Principal = Depends(require("agendar_relatorios"))) -> Response:
    r = _get(db, sid)
    audit(db, who, "agendamento_excluido", r.name)
    db.delete(r)
    db.commit()
    return Response(status_code=204)


@router.post("/{sid}/send")
def send_now(sid: int, db: Session = Depends(get_db), who: Principal = Depends(require("agendar_relatorios"))) -> dict:
    r = _get(db, sid)
    return {"status": svc.send(db, r, actor=who.username)}


@router.get("/{sid}/preview")
def preview(sid: int, db: Session = Depends(get_db), _: Principal = Depends(require("agendar_relatorios"))) -> Response:
    """Baixa o arquivo que seria enviado, sem mandar e-mail."""
    r = _get(db, sid)
    start, end = svc.period_for(r.frequency, today_local())
    try:
        filename, content, mime = svc.build_report(db, r, start, end)
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    return Response(content, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
