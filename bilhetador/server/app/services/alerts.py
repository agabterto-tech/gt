"""Regras de alerta, controle de reenvio e disparo de e-mails."""
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import AlertDelivery, AlertIncident, AlertRecipient, AlertState, Printer, PrinterSupply, PrintServer, SupplyItem, SupplyReading
from app.services import alert_config, reports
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
STATUS_ACTION = {"PaperJam": "Retirar o papel atolado e conferir o trajeto do papel.",
                 "PaperOut": "Abastecer a bandeja de papel.", "NoToner": "Trocar o toner e registrar a saída do estoque.",
                 "TonerLow": "Separar toner de reposição.", "DoorOpen": "Fechar a tampa indicada no painel da impressora.",
                 "OutputBinFull": "Esvaziar a bandeja de saída.", "Offline": "Verificar energia, cabo de rede e IP da impressora.",
                 "Error": "Ver o código de erro no painel da impressora; se persistir, abrir chamado com o fornecedor.",
                 "UserIntervention": "Atender a mensagem exibida no painel da impressora.",
                 "OutOfMemory": "Reiniciar a impressora; documentos muito grandes podem precisar ser divididos."}
KIND_LABEL = {"toner": "Toner", "cilindro": "Cilindro", "fusor": "Fusor", "residuo": "Coletor de resíduo",
              "tinta": "Tinta", "outro": "Insumo", "papel": "Papel"}


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


def evaluate(db: Session, settings: Settings) -> list[Alert]:
    now = datetime.now(UTC)
    alerts: list[Alert] = []
    rules = alert_config.current(settings)

    # 1) Insumos dentro das impressoras
    rows = db.execute(select(PrinterSupply, Printer).join(Printer, Printer.id == PrinterSupply.printer_id)
                      .where(Printer.active.is_(True))).all()
    for sup, printer in rows:
        if sup.level_pct is None or sup.level_pct > rules.supply_warn_pct:
            continue
        sev = "critico" if sup.level_pct <= rules.supply_crit_pct else "atencao"
        where = f" · {printer.location}" if printer.location else ""
        alerts.append(Alert(f"insumo:{printer.id}:{sup.name}", "insumos", sev,
                            f"{sup.name} em {sup.level_pct}% — {printer.name}",
                            f"{KIND_LABEL.get(sup.kind, 'Insumo')}{where}.", ref_kind="printer", ref_id=printer.id,
                            action=("Trocar agora e registrar a saída do estoque para esta impressora." if sev == "critico"
                                    else "Separar o insumo no almoxarifado e programar a troca.")))

    # 2) Estoque
    for item in db.scalars(select(SupplyItem).where(SupplyItem.active.is_(True))):
        if item.quantity <= item.min_quantity:
            sev = "critico" if item.quantity <= 0 else "atencao"
            alerts.append(Alert(f"estoque:{item.id}", "estoque", sev,
                                f"Estoque de {item.name}: {item.quantity} {item.unit}",
                                f"Mínimo configurado: {item.min_quantity} {item.unit}."
                                + (" Estoque zerado." if item.quantity <= 0 else ""), ref_kind="item", ref_id=item.id,
                                action="Abrir pedido de compra e registrar a entrada quando chegar."))

    # 3) Cotas (agregadas para não gerar centenas de alertas)
    q = reports.quota_status(db, today_local())
    over_users = [u for u in q["users"] if u["status"] == "excedida"]
    if over_users:
        alerts.append(Alert("cotas:usuarios:excedida", "cotas", "atencao",
                            f"{len(over_users)} usuário(s) acima da cota mensal", "Cota de páginas excedida no mês.",
                            [f"{u['display_name'] or u['username']}: {u['used']} de {u['quota']} páginas" for u in over_users[:15]]
                            + ([f"... e mais {len(over_users) - 15}"] if len(over_users) > 15 else []),
                            ref_kind="quota", action="Avaliar com os gestores: ajustar a cota ou orientar os usuários."))
    for d in q["departments"]:
        if d["status"] in ("excedida", "alerta"):
            alerts.append(Alert(f"cotas:setor:{d['id']}", "cotas", "critico" if d["status"] == "excedida" else "atencao",
                                f"Setor {d['name']} em {d['pct']:.0f}% da cota",
                                f"{d['used']} de {d['quota']} páginas no mês.", ref_kind="department", ref_id=d["id"],
                                action="Avisar o gestor do setor; se necessário, revisar a cota."))

    # 4) Servidores de impressão sem contato do agente
    limit = timedelta(minutes=settings.alert_agent_silence_minutes)
    for srv in db.scalars(select(PrintServer).where(PrintServer.active.is_(True))):
        seen = _aware(srv.last_seen_at)
        created = _aware(srv.created_at) or now
        if seen is None and now - created > limit:
            alerts.append(Alert(f"servidor:{srv.id}", "servidores", "critico", f"Servidor {srv.name} nunca enviou dados",
                                "O agente ainda não se comunicou com o painel.", ref_kind="server", ref_id=srv.id,
                                action="Conferir a instalação do agente, a chave e o acesso HTTPS ao painel."))
        elif seen is not None and now - seen > limit:
            mins = int((now - seen).total_seconds() // 60)
            alerts.append(Alert(f"servidor:{srv.id}", "servidores", "critico", f"Servidor {srv.name} sem contato há {mins} min",
                                "As impressões deste servidor não estão sendo contabilizadas.", ref_kind="server", ref_id=srv.id,
                                action="Verificar se o servidor está ligado, a tarefa \"Bilhetador Agent\" e o log em C:\\ProgramData\\Bilhetador\\logs."))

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
                                " · ".join(x for x in (p.location, p.host_address) if x), ref_kind="printer", ref_id=p.id,
                                action=STATUS_ACTION.get(p.status, "Verificar a impressora no local.")))
    return alerts


def _link(settings: Settings, fragment: str = "alertas") -> str | None:
    return f"{settings.public_url.rstrip('/')}/#{fragment}" if settings.public_url else None


def send_to(settings: Settings, email: str, alerts: list[Alert], intro: str | None = None) -> None:
    link = _link(settings)
    send_mail(settings, email, subject_for(alerts), render_html(alerts, link, intro), render_text(alerts, link))


def _wants(recipient: AlertRecipient, alert: Alert) -> bool:
    """Assunto marcado e gravidade igual ou acima da mínima do destinatário."""
    return (alert.topic in {t.strip() for t in recipient.topics.split(",")}
            and RANK[alert.severity] >= RANK.get(recipient.min_severity or "atencao", 1))


def run_alerts(db: Session, settings: Settings | None = None, *, force: bool = False) -> dict:
    """Avalia as regras, envia e-mail dos alertas novos, agravados ou lembretes e limpa os resolvidos."""
    settings = settings or get_settings()
    if db.get_bind().dialect.name == "postgresql":
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(7262023)")):
            return {"skipped": "outra instância está verificando"}
    alerts = evaluate(db, settings)
    now = datetime.now(UTC)
    states = {s.key: s for s in db.scalars(select(AlertState))}
    reminder = timedelta(hours=alert_config.current(settings).reminder_hours)

    due: list[Alert] = []
    for a in alerts:
        st = states.get(a.key)
        if st is None:
            inc = AlertIncident(key=a.key, topic=a.topic, severity=a.severity, title=a.title[:255],
                                detail=(a.detail or "")[:512] or None, ref_kind=a.ref_kind, ref_id=a.ref_id, opened_at=now)
            db.add(inc)
            db.flush()
            states[a.key] = st = AlertState(key=a.key, severity=a.severity, first_seen=now, incident_id=inc.id, notify_count=0)
            db.add(st)
            due.append(a)
            continue
        last = _aware(st.last_sent)
        worse = RANK[a.severity] > RANK[st.severity]
        if worse:   # agravou: avisa mesmo se já reconhecido
            st.acknowledged_by = st.acknowledged_at = st.ack_comment = None
            inc = db.get(AlertIncident, st.incident_id) if st.incident_id else None
            if inc is not None:
                inc.severity, inc.title = a.severity, a.title[:255]
        if force or last is None or worse or (st.acknowledged_at is None and now - last >= reminder):
            due.append(a)
        st.severity = a.severity
    active = {a.key for a in alerts}
    for key, st in states.items():
        if key not in active:
            inc = db.get(AlertIncident, st.incident_id) if st.incident_id else None
            if inc is not None and inc.resolved_at is None:
                inc.resolved_at = now
            db.delete(st)  # resolvido: se voltar a ocorrer, abre nova ocorrência e avisa de novo

    # Envio por destinatário: cada um tem assuntos, gravidade mínima e horário próprios.
    deliveries = {(d.key, d.recipient_id): d for d in db.scalars(select(AlertDelivery))}
    for (key, rid), d in list(deliveries.items()):
        if key not in active:
            db.delete(d)
            del deliveries[(key, rid)]
    sent_to = 0
    if alerts and smtp_configured(settings):
        recipients = db.scalars(select(AlertRecipient).where(AlertRecipient.active.is_(True))).all()
        notified: set[str] = set()
        for r in recipients:
            open_now = force or alert_config.in_window(r, now)
            mine: list[Alert] = []
            for a in alerts:
                if not _wants(r, a) or not (open_now or (a.severity == "critico" and r.critical_anytime)):
                    continue
                d, st = deliveries.get((a.key, r.id)), states[a.key]
                if d is not None and RANK[a.severity] < RANK[d.severity]:
                    d.severity = a.severity  # melhorou: registra para avisar se voltar a piorar
                if (force or d is None or RANK[a.severity] > RANK[d.severity]
                        or (st.acknowledged_at is None and now - _aware(d.last_sent) >= reminder)):
                    mine.append(a)
            if not mine:
                continue
            try:
                send_to(settings, r.email, mine)
            except Exception:  # noqa: BLE001 - uma falha de SMTP não pode derrubar o agendador
                log.exception("Falha ao enviar alerta para %s", r.email)
                continue
            sent_to += 1
            for a in mine:
                d = deliveries.get((a.key, r.id))
                if d is None:
                    d = deliveries[(a.key, r.id)] = AlertDelivery(key=a.key, recipient_id=r.id, severity=a.severity, last_sent=now)
                    db.add(d)
                d.severity, d.last_sent = a.severity, now
                notified.add(a.key)
        for key in notified:
            st = states[key]
            st.last_sent = now
            st.notify_count = (st.notify_count or 0) + 1
            inc = db.get(AlertIncident, st.incident_id) if st.incident_id else None
            if inc is not None:
                inc.notify_count = st.notify_count
    # histórico de leituras de toner: mantém 400 dias
    db.execute(delete(SupplyReading).where(SupplyReading.at < now - timedelta(days=400)))
    db.commit()
    return {"alerts": len(alerts), "due": len(due), "emails": sent_to}
