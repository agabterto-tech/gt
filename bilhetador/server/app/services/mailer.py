"""Envio de e-mail (SMTP) e modelo HTML dos alertas, com cores por severidade."""
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from html import escape

from app.config import Settings
from app.services import smtp

# Severidades: cor principal, fundo suave e rótulo (paleta institucional Unimed)
SEVERITY = {
    "critico": {"label": "CRÍTICO", "color": "#d6103f", "soft": "#fde7ec", "icon": "&#9888;"},
    "atencao": {"label": "ATENÇÃO", "color": "#e8710a", "soft": "#fff1e3", "icon": "&#9888;"},
    "info": {"label": "OK", "color": "#00995d", "soft": "#e6f5ee", "icon": "&#10003;"},
}
RANK = {"info": 0, "atencao": 1, "critico": 2}


@dataclass
class Alert:
    key: str
    topic: str  # insumos | estoque | cotas | servidores | impressoras
    severity: str  # critico | atencao
    title: str
    detail: str = ""
    lines: list[str] = field(default_factory=list)
    ref_kind: str | None = None   # printer | server | item | department | quota
    ref_id: int | None = None
    action: str | None = None     # o que fazer (orientação para quem recebe)


def smtp_configured(settings: Settings) -> bool:
    return smtp.effective(settings) is not None


def send_mail(settings: Settings, to: str, subject: str, html: str, text: str,
              attachments: list[tuple[str, bytes, str]] | None = None, cfg: smtp.SmtpConfig | None = None,
              cc: list[str] | None = None, reply_to: str | None = None) -> None:
    """Envia e-mail; `attachments` = [(nome do arquivo, conteúdo, mime "tipo/subtipo")].

    `cfg` permite testar uma configuração antes de salvar; sem ele usa a efetiva (painel ou .env).
    """
    cfg = cfg or smtp.effective(settings)
    if cfg is None:
        raise RuntimeError("SMTP não configurado")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg.from_addr, to, subject
    if cc:
        msg["Cc"] = ", ".join(cc)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    _embed_logo(msg, html)
    for filename, content, mime in attachments or []:
        maintype, subtype = mime.split(";")[0].split("/", 1)
        msg.add_attachment(content, maintype=maintype, subtype=subtype, filename=filename)
    context = ssl.create_default_context()
    if cfg.security == "ssl":
        client = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=20, context=context)
    else:
        client = smtplib.SMTP(cfg.host, cfg.port, timeout=20)
    with client:
        if cfg.security == "starttls":
            client.starttls(context=context)
        if cfg.username:
            client.login(cfg.username, cfg.password or "")
        client.send_message(msg)


def _embed_logo(msg: EmailMessage, html: str) -> None:
    """Anexa o logo institucional como imagem relacionada (cid) quando o HTML o referencia."""
    from app.services.branding import load
    from app.services.email_layout import LOGO_CID

    if f"cid:{LOGO_CID}" not in html:
        return
    brand = load()
    if not brand.logo:
        return
    maintype, subtype = (brand.logo_mime or "image/png").split("/", 1)
    html_part = msg.get_payload()[-1]
    html_part.add_related(brand.logo, maintype=maintype, subtype=subtype, cid=f"<{LOGO_CID}>",
                          filename=f"logo.{'jpg' if subtype == 'jpeg' else subtype}")


def subject_for(alerts: list[Alert]) -> str:
    crit = sum(a.severity == "critico" for a in alerts)
    warn = sum(a.severity == "atencao" for a in alerts)
    parts = ([f"{crit} crítico(s)"] if crit else []) + ([f"{warn} de atenção"] if warn else [])
    tag = "CRÍTICO" if crit else "ATENÇÃO" if warn else "OK"
    return f"[{tag}] Alertas de impressão: {', '.join(parts) or 'verificação concluída'}"


def render_text(alerts: list[Alert], link: str | None) -> str:
    out = ["BILHETADOR - ALERTAS", ""]
    for a in sorted(alerts, key=lambda x: -RANK[x.severity]):
        out.append(f"[{SEVERITY[a.severity]['label']}] {a.title}")
        if a.detail:
            out.append(f"  {a.detail}")
        out.extend(f"  - {line}" for line in a.lines)
        if a.action:
            out.append(f"  O que fazer: {a.action}")
        out.append("")
    if link:
        out.append(f"Abrir o painel: {link}")
    return "\n".join(out)


TOPIC_LABELS = {"insumos": "Toner nas impressoras", "estoque": "Estoque", "cotas": "Cotas",
                "servidores": "Servidores de impressão", "impressoras": "Falhas de impressora"}


def render_html(alerts: list[Alert], link: str | None, intro: str | None = None) -> str:
    from app.services import email_layout as L

    worst = max((a.severity for a in alerts), key=lambda s: RANK[s], default="info")
    w = SEVERITY[worst]
    crit = sum(a.severity == "critico" for a in alerts)
    warn = sum(a.severity == "atencao" for a in alerts)
    headline = (f"{crit} alerta(s) crítico(s)" if crit else "") + (" e " if crit and warn else "") + \
               (f"{warn} de atenção" if warn else "") or "Tudo certo"
    dark = {"critico": "#a10a2f", "atencao": "#b45309"}.get(worst, L.VERDE_ESCURO)

    def card(a: Alert) -> str:
        s = SEVERITY[a.severity]
        lines = "".join(f'<li style="margin:2px 0">{escape(line)}</li>' for line in a.lines)
        return f'''
<tr><td style="padding:0 32px 12px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:separate;background:#ffffff;border:1px solid {L.LINHA};border-left:5px solid {s["color"]};border-radius:10px">
  <tr><td style="padding:14px 18px">
   <span style="display:inline-block;background:{s["soft"]};color:{s["color"]};font:700 10px/1 {L.FONT};letter-spacing:.1em;padding:5px 9px;border-radius:999px">{s["label"]}</span>
   <span style="font:600 10px {L.FONT};color:{L.MUTED};margin-left:8px;text-transform:uppercase;letter-spacing:.08em">{escape(TOPIC_LABELS.get(a.topic, a.topic))}</span>
   <div style="font:700 16px/1.35 {L.FONT};color:{L.TINTA};margin-top:9px">{escape(a.title)}</div>
   {f'<div style="font:13px/1.5 {L.FONT};color:{L.TEXTO};margin-top:3px">{escape(a.detail)}</div>' if a.detail else ""}
   {f'<ul style="font:13px/1.5 {L.FONT};color:{L.TEXTO};margin:8px 0 0;padding-left:18px">{lines}</ul>' if lines else ""}
   {f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:10px"><tr><td style="background:{L.VERDE_SUAVE};border-radius:8px;padding:8px 12px;font:13px/1.45 {L.FONT};color:{L.TINTA}"><b style="color:{L.VERDE_ESCURO}">O que fazer:</b> {escape(a.action)}</td></tr></table>' if a.action else ""}
  </td></tr>
 </table>
</td></tr>'''

    summary = L.kpi_grid([("Críticos", str(crit), "ação imediata" if crit else "nenhum", SEVERITY["critico"]["color"] if crit else None),
                          ("Atenção", str(warn), "programar tratamento" if warn else "nenhum", SEVERITY["atencao"]["color"] if warn else None)])
    body = (L.paragraph(intro) if intro else "") + summary + L.section_title("Ocorrências") + \
        "".join(card(a) for a in sorted(alerts, key=lambda x: -RANK[x.severity])) + \
        '<tr><td style="height:10px;line-height:10px;font-size:0">&nbsp;</td></tr>'
    return L.layout(kicker=f"Alerta de impressão · {w['label']}", title=headline,
                    subtitle="Monitoramento de impressoras, insumos e servidores de impressão.",
                    body=body, accent=w["color"] if worst != "info" else L.VERDE, accent_dark=dark, link=link,
                    preheader=f"{headline}: " + "; ".join(a.title for a in alerts[:3]),
                    note="Você recebe este e-mail por estar na lista de alertas do Bilhetador. Alertas ativos são repetidos "
                         "conforme as regras de envio, exceto os já reconhecidos no painel (voltam a avisar se piorarem).")
