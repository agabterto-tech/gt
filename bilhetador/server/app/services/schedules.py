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


def _num(v) -> str:
    return f"{int(v):,}".replace(",", ".")


def _money(v) -> str:
    return f"R$\u00a0{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _delta(cur, prev, money=False) -> tuple[str | None, str | None]:
    if not prev:
        return ("sem base no período anterior", None)
    pct = (float(cur) - float(prev)) / float(prev) * 100
    if abs(pct) < 0.5:
        return ("estável em relação ao período anterior", None)
    arrow = "▲" if pct > 0 else "▼"
    color = "#b45309" if pct > 0 else "#00995d"  # imprimir mais é custo: alta em laranja, queda em verde
    return (f"{arrow} {abs(pct):.0f}% em relação ao período anterior", color)


def summary_data(db: Session, rep: ScheduledReport, start: date, end: date) -> dict | None:
    """Números do período para o corpo do e-mail (mesmo escopo e filtros do arquivo)."""
    from app.routers import reports as rep_r
    from app.services import reports

    if rep.kind not in GROUPED and rep.kind != "jobs":
        return None
    who = owner_principal(db, rep.created_by)
    if not who.can("ver_relatorios"):
        return None
    flt = rep_r.job_filter(**({k: None for k in JOB_FILTERS} | _filter_kwargs(json.loads(rep.filters or "{}"))), who=who)
    span = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span - 1)
    by = rep.kind if rep.kind in GROUPED and rep.kind not in ("day", "month") else "department"
    return {"cur": reports.kpis(db, start, end, where=flt), "prev": reports.kpis(db, prev_start, prev_end, where=flt),
            "by": by, "top": reports.grouped(db, start, end, by, 5, where=flt)}


TOP_TITLE = {"department": "Setores que mais imprimiram", "user": "Usuários que mais imprimiram",
             "printer": "Impressoras mais usadas", "server": "Servidores com mais impressões",
             "client": "Estações que mais imprimiram", "group": "Grupos que mais imprimiram"}


def _html(rep: ScheduledReport, start: date, end: date, link: str | None, *, filename: str = "", size: int = 0,
          data: dict | None = None) -> str:
    from app.services import email_layout as L

    same_day = start == end
    period_txt = f"{start:%d/%m/%Y}" if same_day else f"{start:%d/%m/%Y} a {end:%d/%m/%Y}"
    kind = KIND_LABELS.get(rep.kind, rep.kind)
    body = L.paragraph(f"Segue o relatório {FREQ_LABELS.get(rep.frequency, '').lower()} \u201c{rep.name}\u201d, "
                       f"referente a {period_txt}. O arquivo completo está em anexo.")
    if data:
        c, p = data["cur"], data["prev"]
        body += L.section_title("Resumo do período")
        body += L.kpi_grid([
            ("Páginas impressas", _num(c["pages"]), *_delta(c["pages"], p["pages"])),
            ("Custo estimado", _money(c["cost"]), *_delta(c["cost"], p["cost"])),
            ("Trabalhos", _num(c["jobs"]), f"{_num(c['active_users'])} usuário(s) · {_num(c['active_printers'])} impressora(s)", None),
            ("Páginas coloridas", f"{str(c['color_pct']).replace('.', ',')}%", f"{_num(c['color_pages'])} de {_num(c['pages'])} páginas", None),
        ])
        if data["top"]:
            body += L.section_title(TOP_TITLE.get(data["by"], "Destaques"))
            body += L.data_table(["", "Páginas", "Custo"],
                                 [[f"{i}. {r['name']}", _num(r["pages"]), _money(r["cost"])] for i, r in enumerate(data["top"], 1)],
                                 ["left", "right", "right"])
    body += L.section_title("Dados do relatório")
    rows = [("Relatório", rep.name), ("Tipo", kind), ("Período", period_txt),
            ("Frequência", FREQ_LABELS.get(rep.frequency, "")), ("Solicitado por", rep.created_by)]
    if filename:
        kb = max(1, round(size / 1024))
        rows.append(("Arquivo em anexo", f"{filename} ({'PDF' if filename.endswith('.pdf') else 'Excel'}, {kb} KB)"))
    body += L.info_table(rows)
    body += L.callout("<b>Integridade:</b> o PDF traz no rodapé o hash SHA-256 do conteúdo, a data de emissão e a "
                      "paginação, e termina com campos de assinatura para conferência.")
    return L.layout(kicker=f"Relatório {FREQ_LABELS.get(rep.frequency, '').lower()} · {kind}", title=rep.name,
                    subtitle=f"Período: {period_txt}", body=body, link=link, link_label="Abrir relatórios no painel",
                    preheader=(f"{_num(data['cur']['pages'])} páginas, {_money(data['cur']['cost'])} em {period_txt}"
                               if data else f"{kind} · {period_txt}"),
                    note="Você recebe este relatório porque foi incluído no agendamento. Para deixar de receber, "
                         "peça ao administrador do painel.")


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
        try:
            data = summary_data(db, rep, start, end)
        except Exception:  # noqa: BLE001 - o resumo é cortesia; o anexo é o que vale
            log.exception("Resumo do relatório agendado %s", rep.id)
            data = None
        html = _html(rep, start, end, link, filename=filename, size=len(content), data=data)
        if data:
            c = data["cur"]
            text += f"\nPáginas: {_num(c['pages'])} · Custo: {_money(c['cost'])} · Trabalhos: {_num(c['jobs'])}"
        for to in [r.strip() for r in rep.recipients.split(",") if r.strip()]:
            mailer.send_mail(settings, to, subject, html, text, [(filename, content, mime)])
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
