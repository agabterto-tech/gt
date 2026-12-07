"""Chamados de manutenção e pedidos de insumo ao fornecedor: protocolo, e-mail e linha do tempo."""
import logging
import re
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import Printer, PrinterSupply, PrintServer, ServiceTicket, TicketEvent, Vendor
from app.services import email_layout as L
from app.services import mailer

log = logging.getLogger("bilhetador.chamados")

KIND_LABEL = {"manutencao": "Chamado de manutenção", "insumo": "Pedido de insumo"}
STATUS_LABEL = {"aberto": "Aberto", "enviado": "Enviado ao fornecedor", "em_atendimento": "Em atendimento",
                "resolvido": "Resolvido", "cancelado": "Cancelado"}
PRIORITY_LABEL = {"normal": "Normal", "urgente": "Urgente"}
EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


def protocol(t: ServiceTicket) -> str:
    opened = t.opened_at if t.opened_at.tzinfo else t.opened_at.replace(tzinfo=UTC)
    return f"CH-{opened:%Y}-{t.id:05d}"


def split_emails(raw: str | None) -> list[str]:
    return [e for e in (x.strip().lower() for x in re.split(r"[,;\s]+", raw or "")) if e]


def event(db: Session, t: ServiceTicket, actor: str, kind: str, note: str | None = None) -> None:
    db.add(TicketEvent(ticket_id=t.id, actor=actor, kind=kind, note=(note or "")[:1000] or None, at=datetime.now(UTC)))


def _printer_rows(db: Session, p: Printer | None) -> list[tuple[str, str]]:
    if p is None:
        return []
    srv = db.get(PrintServer, p.server_id)
    rows = [("Impressora / fila", p.name), ("Modelo", p.driver or "—"), ("Nº de série", p.serial_number or "não cadastrado"),
            ("Patrimônio", p.asset_tag or "não cadastrado"), ("Local", p.location or "—"),
            ("Endereço IP", p.host_address or "—"), ("Servidor", srv.name if srv else "—")]
    return rows


def render(db: Session, t: ServiceTicket, *, link: str | None = None) -> tuple[str, str, str]:
    """Assunto, HTML e texto do e-mail ao fornecedor."""
    from app.services.branding import load

    brand = load()
    p = db.get(Printer, t.printer_id) if t.printer_id else None
    proto = protocol(t)
    kind = KIND_LABEL.get(t.kind, t.kind)
    urgent = t.priority == "urgente"
    ident = p.name if p else t.title
    serial = f" · Série {p.serial_number}" if p and p.serial_number else ""
    subject = f"[{brand.org_name}] {'URGENTE · ' if urgent else ''}{kind} {proto} · {ident}{serial}"

    req = [("Protocolo interno", proto), ("Tipo", kind), ("Prioridade", PRIORITY_LABEL.get(t.priority, t.priority)),
           ("Aberto em", (t.opened_at if t.opened_at.tzinfo else t.opened_at.replace(tzinfo=UTC))
            .astimezone(_tz()).strftime("%d/%m/%Y às %H:%M"))]
    if t.kind == "insumo":
        req += [("Insumo", t.supply_name or "—"), ("Quantidade", str(t.quantity or 1))]
    if t.error_code:
        req.append(("Código no painel", t.error_code))
    if t.meter:
        req.append(("Contador atual", f"{t.meter:,}".replace(",", ".")))
    body = L.paragraph("Prezados, solicitamos o atendimento abaixo. Por favor, respondam a este e-mail informando o "
                       "protocolo de vocês e a previsão de atendimento.")
    body += L.section_title("Solicitação")
    body += L.info_table(req)
    body += L.section_title("Descrição")
    body += L.callout(f"<b>{L.e(t.title)}</b>" + (f"<br>{L.e(t.description).replace(chr(10), '<br>')}" if t.description else ""),
                      "#d6103f" if urgent else L.VERDE)
    if p:
        body += L.section_title("Equipamento")
        body += L.info_table(_printer_rows(db, p))
        sups = db.scalars(select(PrinterSupply).where(PrinterSupply.printer_id == p.id).order_by(PrinterSupply.kind, PrinterSupply.name)).all()
        if sups:
            body += L.section_title("Níveis de insumo (leitura automática)")
            body += L.data_table(["Insumo", "Nível"], [[s.name, "—" if s.level_pct is None else f"{s.level_pct}%"] for s in sups],
                                 ["left", "right"])
        if p.status and p.status != "Normal":
            from app.services.alerts import STATUS_LABEL as PST
            body += L.callout(f"<b>Situação informada pelo Windows:</b> impressora {L.e(PST.get(p.status, p.status))}.", "#e8710a")
    contact = [("Solicitante", t.opened_by)]
    if t.contact_name:
        contact.append(("Contato no local", t.contact_name))
    if t.contact_phone:
        contact.append(("Telefone", t.contact_phone))
    contact.append(("Unidade", f"{brand.org_name} · {brand.unit_name}"))
    body += L.section_title("Contato")
    body += L.info_table(contact)
    html = L.layout(kicker=f"{kind} · {proto}", title=t.title, subtitle=(f"{ident}{serial}" + (" · URGENTE" if urgent else "")),
                    body=body, accent="#d6103f" if urgent else L.VERDE, accent_dark="#a10a2f" if urgent else L.VERDE_ESCURO,
                    link=link, link_label="Abrir portal do fornecedor",
                    preheader=f"{kind} {proto}: {t.title}",
                    note=f"Ao responder, mantenha o protocolo {proto} no assunto para facilitar o acompanhamento.",
                    no_reply=False)
    text_lines = [f"{kind} {proto}", f"Prioridade: {PRIORITY_LABEL.get(t.priority, t.priority)}", "", t.title]
    if t.description:
        text_lines += ["", t.description]
    if t.kind == "insumo":
        text_lines += ["", f"Insumo: {t.supply_name or '—'}  Quantidade: {t.quantity or 1}"]
    text_lines += [""] + [f"{k}: {v}" for k, v in _printer_rows(db, p)] + [""] + [f"{k}: {v}" for k, v in contact]
    return subject, html, "\n".join(text_lines)


def _tz():
    from app.services.periods import tz
    return tz()


def send(db: Session, t: ServiceTicket, actor: str, settings: Settings | None = None, extra_cc: list[str] | None = None) -> str:
    """Envia o e-mail ao fornecedor e registra o resultado. Nunca levanta exceção: o chamado fica salvo."""
    settings = settings or get_settings()
    vendor = db.get(Vendor, t.vendor_id) if t.vendor_id else None
    if vendor is None or not vendor.support_email:
        status = "Sem e-mail do fornecedor: chamado registrado só no Bilhetador"
    elif not mailer.smtp_configured(settings):
        status = "SMTP não configurado: chamado registrado só no Bilhetador"
    else:
        subject, html, text = render(db, t, link=vendor.portal_url)
        cc = list(dict.fromkeys(split_emails(vendor.cc_emails) + (extra_cc or [])))
        try:
            mailer.send_mail(settings, vendor.support_email, subject, html, text, cc=cc or None)
            t.sent_at = datetime.now(UTC)
            if t.status == "aberto":
                t.status = "enviado"
            status = f"Enviado para {vendor.support_email}" + (f" (cópia: {', '.join(cc)})" if cc else "")
        except Exception as exc:  # noqa: BLE001
            from app.services.smtp import explain
            log.warning("Falha ao enviar chamado %s: %s", t.id, exc)
            status = f"Falha no envio: {explain(exc)}"
    t.email_status = status[:255]
    event(db, t, actor, "email", status)
    return status


def dispatch(db: Session, t: ServiceTicket, actor: str, *, email: bool = True, extra_cc: list[str] | None = None) -> None:
    """Portal do fornecedor primeiro (quando a impressora está ligada a uma sede); e-mail se não der."""
    from app.services import vendor_portal

    result = vendor_portal.submit_ticket(db, t, actor)
    if result is not None and result.ok:
        return
    if email:
        send(db, t, actor, extra_cc=extra_cc)


def out(db: Session, t: ServiceTicket, *, detail: bool = False) -> dict:
    p = db.get(Printer, t.printer_id) if t.printer_id else None
    v = db.get(Vendor, t.vendor_id) if t.vendor_id else None
    now = datetime.now(UTC)
    opened = t.opened_at if t.opened_at.tzinfo else t.opened_at.replace(tzinfo=UTC)
    end = t.resolved_at if t.resolved_at else now
    end = end if end.tzinfo else end.replace(tzinfo=UTC)
    hours = round((end - opened).total_seconds() / 3600, 1)
    d = {"id": t.id, "protocol": protocol(t), "kind": t.kind, "kind_label": KIND_LABEL.get(t.kind, t.kind),
         "priority": t.priority, "status": t.status, "status_label": STATUS_LABEL.get(t.status, t.status),
         "title": t.title, "description": t.description, "supply_name": t.supply_name, "quantity": t.quantity,
         "printer_id": t.printer_id, "printer": p.name if p else None, "location": p.location if p else None,
         "serial_number": p.serial_number if p else None, "asset_tag": p.asset_tag if p else None,
         "vendor_id": t.vendor_id, "vendor": v.name if v else None, "vendor_portal": v.portal_url if v else None,
         "vendor_ref": t.vendor_ref, "opened_by": t.opened_by, "opened_at": opened, "sent_at": t.sent_at,
         "email_status": t.email_status, "resolved_at": t.resolved_at, "resolved_by": t.resolved_by,
         "contact_name": t.contact_name, "contact_phone": t.contact_phone, "alert_key": t.alert_key,
         "meter": t.meter, "error_code": t.error_code, "portal_status": t.portal_status,
         "hours_open": hours, "sla_hours": v.sla_hours if v else None,
         "sla_breached": bool(v and v.sla_hours and hours > v.sla_hours)}
    if detail:
        from app.services import vendor_portal
        link = vendor_portal.link_for(db, t.printer_id)
        d["portal"] = ({"account": link[1].label, "serial": link[0].serial, "remote_id": link[0].remote_id,
                        "url": f"{link[1].base_url.rstrip('/')}/cliente/multifuncionais_ordens.php?id={link[0].remote_id}"}
                       if link else None)
        evs = db.scalars(select(TicketEvent).where(TicketEvent.ticket_id == t.id).order_by(TicketEvent.at)).all()
        d["events"] = [{"at": e.at, "actor": e.actor, "kind": e.kind, "note": e.note} for e in evs]
    return d

