"""Relatórios agendados: gera o PDF/Excel do período anterior e envia por e-mail."""
import json
import logging
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.config import Settings, get_settings
from app.models import PanelAccount, ScheduledReport
from app.security import PERMISSIONS, Principal, audit, principal_from_account
from app.services import mailer
from app.services.periods import today_local, tz

log = logging.getLogger("bilhetador.agendados")


def load_brand():
    from app.services.branding import load

    return load()

GROUPED = ("department", "user", "printer", "server", "client", "day", "month", "group")
KIND_LABELS = {"department": "Consumo por setor", "user": "Consumo por usuário", "printer": "Consumo por impressora",
               "server": "Consumo por servidor", "client": "Consumo por estação", "day": "Consumo por dia",
               "month": "Consumo por mês", "group": "Consumo por grupo", "jobs": "Extrato de impressões",
               "quotas": "Cotas do mês", "audit": "Auditoria"}
FREQ_LABELS = {"daily": "Diário", "weekly": "Semanal", "monthly": "Mensal"}
JOB_FILTERS = {"user_id": int, "printer_id": int, "server_id": int, "department_id": int, "group_id": int,
               "min_pages": int, "max_pages": int, "color": "bool", "duplex": "bool", "document": str,
               "client_host": str}
SEND_HOUR = 7  # envia a partir das 7h (horário local)


def period_for(frequency: str, today: date) -> tuple[date, date]:
    """Último período completo: ontem, semana passada (seg-dom) ou mês passado."""
    if frequency == "daily":
        d = today - timedelta(days=1)
        return d, d
    if frequency == "weekly":
        end = today - timedelta(days=today.weekday() + 1)
        return end - timedelta(days=6), end
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def owner_principal(db: Session, username: str) -> Principal:
    """O relatório respeita o escopo de setores de quem o criou."""
    acct = db.scalar(select(PanelAccount).where(PanelAccount.username == username))
    if acct is not None:
        return principal_from_account(acct)
    return Principal(username, username, "admin", frozenset(PERMISSIONS), (), "env")


def _filter_kwargs(filters: dict) -> dict:
    out = {}
    for key, kind in JOB_FILTERS.items():
        raw = filters.get(key)
        if raw in (None, ""):
            continue
        try:
            out[key] = (str(raw).lower() == "true") if kind == "bool" else kind(raw)
        except ValueError:
            continue
    return out


def build_report(db: Session, rep: ScheduledReport, start: date, end: date) -> tuple[str, bytes, str]:
    """Gera o arquivo reaproveitando os mesmos relatórios do painel."""
    from app.routers import admin as admin_r
    from app.routers import reports as rep_r

    who = owner_principal(db, rep.created_by)
    filters = json.loads(rep.filters or "{}")
    kwargs = _filter_kwargs(filters)
    query = {k: str(v).lower() if isinstance(v, bool) else v for k, v in kwargs.items()}
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [],
                       "query_string": urlencode(query).encode()})
    p = (start, end)
    if rep.kind in GROUPED or rep.kind == "jobs":
        if not who.can("ver_relatorios"):
            raise PermissionError("o dono do agendamento não tem mais permissão de ver relatórios")
        flt = rep_r.job_filter(**({k: None for k in JOB_FILTERS} | kwargs), who=who)
        if rep.kind == "jobs":
            resp = rep_r.export_jobs(request, p, filters.get("q") or None, rep.fmt, flt, db, who)
        else:
            resp = rep_r.report(rep.kind, request, rep.fmt, p, flt, db, who)
    elif rep.kind == "quotas":
        if not who.can("ver_relatorios"):
            raise PermissionError("o dono do agendamento não tem mais permissão de ver relatórios")
        resp = rep_r.export_quotas(rep.fmt, db, who)
    elif rep.kind == "audit":
        if not who.can("ver_auditoria"):
            raise PermissionError("o dono do agendamento não tem mais permissão de ver auditoria")
        resp = admin_r.export_audit(rep.fmt, filters.get("q") or None, filters.get("actor") or None,
                                    filters.get("action") or None, start, end, db, who)
    else:
        raise ValueError(f"tipo de relatório desconhecido: {rep.kind}")
    ext = "pdf" if rep.fmt == "pdf" else "xlsx"
    filename = f"{rep.kind}-{start:%Y%m%d}-{end:%Y%m%d}.{ext}"
    return filename, bytes(resp.body), resp.media_type


def _html(rep: ScheduledReport, start: date, end: date, link: str | None) -> str:
    from html import escape

    from app.services.branding import load

    brand = load()
    btn = (f'<p><a href="{escape(link)}" style="background:#00995d;color:#fff;padding:10px 18px;border-radius:6px;'
           f'text-decoration:none">Abrir o painel</a></p>') if link else ""
    return (f'<div style="font-family:Segoe UI,Arial,sans-serif;color:#1f2d2a">'
            f'<div style="background:#00995d;color:#fff;padding:14px 18px;border-radius:8px 8px 0 0">'
            f'<b>{escape(brand.org_name)}</b> · {escape(brand.unit_name)}</div><div style="padding:16px 18px;border:1px solid #d9e5e1;'
            f'border-top:0;border-radius:0 0 8px 8px"><h2 style="margin:0 0 8px;color:#0a5f55">{escape(rep.name)}</h2>'
            f'<p>{escape(KIND_LABELS.get(rep.kind, rep.kind))} · {FREQ_LABELS.get(rep.frequency, "")} · '
            f'período de {start:%d/%m/%Y} a {end:%d/%m/%Y}.</p><p>O arquivo está em anexo.</p>{btn}'
            f'<p style="color:#6b7f7a;font-size:12px">Para deixar de receber, peça ao administrador do painel.</p>'
            f'</div></div>')


def send(db: Session, rep: ScheduledReport, settings: Settings | None = None, *, today: date | None = None,
         actor: str = "agendador") -> str:
    settings = settings or get_settings()
    start, end = period_for(rep.frequency, today or today_local())
    try:
        if not mailer.smtp_configured(settings):
            raise RuntimeError("SMTP não configurado")
        filename, content, mime = build_report(db, rep, start, end)
        subject = f"[{load_brand().org_name}] {rep.name} ({start:%d/%m/%Y} a {end:%d/%m/%Y})"
        text = f"{rep.name}\nPeríodo: {start:%d/%m/%Y} a {end:%d/%m/%Y}\nO arquivo está em anexo."
        link = f"{settings.public_url.rstrip('/')}/#relatorios" if getattr(settings, "public_url", None) else None
        for to in [r.strip() for r in rep.recipients.split(",") if r.strip()]:
            mailer.send_mail(settings, to, subject, _html(rep, start, end, link), text, [(filename, content, mime)])
        status = f"Enviado ({start:%d/%m} a {end:%d/%m})"
    except Exception as exc:  # noqa: BLE001 - registra e segue para os demais
        log.warning("Falha no relatório agendado %s: %s", rep.id, exc)
        db.rollback()
        status = f"Falha: {exc}"[:255]
    rep.last_sent_at = datetime.now(UTC)
    rep.last_status = status
    audit(db, actor, "agendamento_enviado", f"{rep.name}: {status}")
    db.commit()
    return status


def is_due(rep: ScheduledReport, now_local: datetime) -> bool:
    """Devido quando o último período completo terminou depois do último envio."""
    if not rep.active or now_local.hour < SEND_HOUR:
        return False
    _, end = period_for(rep.frequency, now_local.date())
    closed_at = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz())
    last = rep.last_sent_at
    if last is None:
        return True
    last = last if last.tzinfo else last.replace(tzinfo=UTC)
    return last < closed_at


def run_due(db: Session, settings: Settings | None = None, now: datetime | None = None) -> int:
    now_local = (now or datetime.now(UTC)).astimezone(tz())
    sent = 0
    for rep in db.scalars(select(ScheduledReport).where(ScheduledReport.active.is_(True))).all():
        if is_due(rep, now_local):
            send(db, rep, settings, today=now_local.date())
            sent += 1
    return sent
