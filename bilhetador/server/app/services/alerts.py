"""Regras de alerta, controle de reenvio e disparo de e-mails."""
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import AlertRecipient, AlertState, Printer, PrinterSupply, PrintServer, SupplyItem
from app.services import reports
from app.services.mailer import (
    RANK, Alert, render_html, render_text, send_mail, smtp_configured, subject_for,
)
from app.services.periods import today_local

log = logging.getLogger(__name__)

CRITICAL_PRINTER_STATUS = {"Error", "PaperJam", "PaperOut", "NoToner", "OutputBinFull", "DoorOpen",
                           "UserIntervention", "PaperProblem", "OutOfMemory"}
WARNING_PRINTER_STATUS = {"Offline", "TonerLow", "NotAvailable"}
STATUS_LABEL = {"Error": "com erro", "PaperJam": "com papel atolado", "PaperOut": "sem papel", "NoToner": "sem toner",
                "OutputBinFull": "com a bandeja de saída cheia", "DoorOpen": "com a tampa aberta",
                "UserIntervention": "aguardando intervenção", "PaperProblem": "com problema de papel",
                "OutOfMemory": "sem memória", "Offline": "offline", "TonerLow": "com toner baixo",
                "NotAvailable": "indisponível"}
KIND_LABEL = {"toner": "Toner", "cilindro": "Cilindro", "fusor": "Fusor", "residuo": "Coletor de resíduo",
              "tinta": "Tinta", "outro": "Insumo", "papel": "Papel"}


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


def evaluate(db: Session, settings: Settings) -> list[Alert]:
    now = datetime.now(UTC)
    alerts: list[Alert] = []

    # 1) Insumos dentro das impressoras
    rows = db.execute(select(PrinterSupply, Printer).join(Printer, Printer.id == PrinterSupply.printer_id)
                      .where(Printer.active.is_(True))).all()
    for sup, printer in rows:
        if sup.level_pct is None or sup.level_pct > settings.alert_supply_warn_pct:
            continue
        sev = "critico" if sup.level_pct <= settings.alert_supply_crit_pct else "atencao"
        where = f" · {printer.location}" if printer.location else ""
        alerts.append(Alert(f"insumo:{printer.id}:{sup.name}", "insumos", sev,
                            f"{sup.name} em {sup.level_pct}% — {printer.name}",
                            f"{KIND_LABEL.get(sup.kind, 'Insumo')}{where}. Providencie a troca."))

    # 2) Estoque
    for item in db.scalars(select(SupplyItem).where(SupplyItem.active.is_(True))):
        if item.quantity <= item.min_quantity:
            sev = "critico" if item.quantity <= 0 else "atencao"
            alerts.append(Alert(f"estoque:{item.id}", "estoque", sev,
                                f"Estoque de {item.name}: {item.quantity} {item.unit}",
                                f"Mínimo configurado: {item.min_quantity} {item.unit}. "
                                + ("Estoque zerado." if item.quantity <= 0 else "Reponha para evitar falta.")))

    # 3) Cotas (agregadas para não gerar centenas de alertas)
    q = reports.quota_status(db, today_local())
    over_users = [u for u in q["users"] if u["status"] == "excedida"]
    if over_users:
        alerts.append(Alert("cotas:usuarios:excedida", "cotas", "atencao",
                            f"{len(over_users)} usuário(s) acima da cota mensal", "Cota de páginas excedida no mês.",
                            [f"{u['display_name'] or u['username']}: {u['used']} de {u['quota']} páginas" for u in over_users[:15]]
                            + ([f"... e mais {len(over_users) - 15}"] if len(over_users) > 15 else [])))
    for d in q["departments"]:
        if d["status"] in ("excedida", "alerta"):
            alerts.append(Alert(f"cotas:setor:{d['id']}", "cotas", "critico" if d["status"] == "excedida" else "atencao",
                                f"Setor {d['name']} em {d['pct']:.0f}% da cota",
                                f"{d['used']} de {d['quota']} páginas no mês."))

    # 4) Servidores de impressão sem contato do agente
    limit = timedelta(minutes=settings.alert_agent_silence_minutes)
    for srv in db.scalars(select(PrintServer).where(PrintServer.active.is_(True))):
        seen = _aware(srv.last_seen_at)
        created = _aware(srv.created_at) or now
        if seen is None and now - created > limit:
            alerts.append(Alert(f"servidor:{srv.id}", "servidores", "critico", f"Servidor {srv.name} nunca enviou dados",
                                "Confira a instalação do agente e a chave de acesso."))
        elif seen is not None and now - seen > limit:
            mins = int((now - seen).total_seconds() // 60)
            alerts.append(Alert(f"servidor:{srv.id}", "servidores", "critico", f"Servidor {srv.name} sem contato há {mins} min",
                                "As impressões deste servidor não estão sendo contabilizadas."))

    # 5) Estado das impressoras (inventário recente)
    fresh = now - timedelta(hours=3)
    for p in db.scalars(select(Printer).where(Printer.active.is_(True))):
        inv = _aware(p.inventory_at)
        if not p.status or inv is None or inv < fresh:
            continue
        if p.status in CRITICAL_PRINTER_STATUS or p.status in WARNING_PRINTER_STATUS:
            sev = "critico" if p.status in CRITICAL_PRINTER_STATUS else "atencao"
            alerts.append(Alert(f"impressora:{p.id}:{p.status}", "impressoras", sev,
                                f"Impressora {p.name} {STATUS_LABEL.get(p.status, p.status)}",
                                p.location or p.host_address or ""))
    return alerts


def _link(settings: Settings, fragment: str = "alertas") -> str | None:
    return f"{settings.public_url.rstrip('/')}/#{fragment}" if settings.public_url else None


def send_to(settings: Settings, email: str, alerts: list[Alert], intro: str | None = None) -> None:
    link = _link(settings)
    send_mail(settings, email, subject_for(alerts), render_html(alerts, link, intro), render_text(alerts, link))


def _wants(recipient: AlertRecipient, alert: Alert) -> bool:
    return alert.topic in {t.strip() for t in recipient.topics.split(",")}


def run_alerts(db: Session, settings: Settings | None = None, *, force: bool = False) -> dict:
    """Avalia as regras, envia e-mail dos alertas novos, agravados ou lembretes e limpa os resolvidos."""
    settings = settings or get_settings()
    if db.get_bind().dialect.name == "postgresql":
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(7262023)")):
            return {"skipped": "outra instância está verificando"}
    alerts = evaluate(db, settings)
    now = datetime.now(UTC)
    states = {s.key: s for s in db.scalars(select(AlertState))}
    reminder = timedelta(hours=settings.alerts_reminder_hours)

    due: list[Alert] = []
    for a in alerts:
        st = states.get(a.key)
        if st is None:
            states[a.key] = st = AlertState(key=a.key, severity=a.severity, first_seen=now)
            db.add(st)
            due.append(a)
            continue
        last = _aware(st.last_sent)
        if force or last is None or RANK[a.severity] > RANK[st.severity] or now - last >= reminder:
            due.append(a)
        st.severity = a.severity
    active = {a.key for a in alerts}
    for key, st in states.items():
        if key not in active:
            db.delete(st)  # resolvido: se voltar a ocorrer, avisa de novo

    sent_to = 0
    if due and smtp_configured(settings):
        recipients = db.scalars(select(AlertRecipient).where(AlertRecipient.active.is_(True))).all()
        delivered: set[str] = set()
        for r in recipients:
            mine = [a for a in due if _wants(r, a)]
            if not mine:
                continue
            try:
                send_to(settings, r.email, mine)
                sent_to += 1
                delivered.update(a.key for a in mine)
            except Exception:  # noqa: BLE001 - uma falha de SMTP não pode derrubar o agendador
                log.exception("Falha ao enviar alerta para %s", r.email)
        for key in delivered:
            states[key].last_sent = now
    db.commit()
    return {"alerts": len(alerts), "due": len(due), "emails": sent_to}
