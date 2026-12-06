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
              attachments: list[tuple[str, bytes, str]] | None = None, cfg: smtp.SmtpConfig | None = None) -> None:
    """Envia e-mail; `attachments` = [(nome do arquivo, conteúdo, mime "tipo/subtipo")].

    `cfg` permite testar uma configuração antes de salvar; sem ele usa a efetiva (painel ou .env).
    """
    cfg = cfg or smtp.effective(settings)
    if cfg is None:
        raise RuntimeError("SMTP não configurado")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg.from_addr, to, subject
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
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


def render_html(alerts: list[Alert], link: str | None, intro: str | None = None) -> str:
    from app.services.branding import load

    brand = load()
    worst = max((a.severity for a in alerts), key=lambda s: RANK[s], default="info")
    w = SEVERITY[worst]
    crit = sum(a.severity == "critico" for a in alerts)
    warn = sum(a.severity == "atencao" for a in alerts)
    headline = (f"{crit} alerta(s) crítico(s)" if crit else "") + (" e " if crit and warn else "") + \
               (f"{warn} de atenção" if warn else "") or "Tudo certo"

    def card(a: Alert) -> str:
        s = SEVERITY[a.severity]
        lines = "".join(f'<li style="margin:2px 0">{escape(line)}</li>' for line in a.lines)
        return f'''
<tr><td style="padding:0 24px 12px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:separate;background:{s["soft"]};border-left:6px solid {s["color"]};border-radius:10px">
  <tr><td style="padding:14px 16px">
   <span style="display:inline-block;background:{s["color"]};color:#ffffff;font:700 11px/1 Arial,sans-serif;letter-spacing:.08em;padding:5px 9px;border-radius:999px">{s["label"]}</span>
   <span style="font:11px Arial,sans-serif;color:#6b7f7a;margin-left:8px;text-transform:uppercase;letter-spacing:.06em">{escape(a.topic)}</span>
   <div style="font:700 16px/1.35 Arial,sans-serif;color:#12312c;margin-top:8px">{escape(a.title)}</div>
   {f'<div style="font:14px/1.5 Arial,sans-serif;color:#2c3e3a;margin-top:4px">{escape(a.detail)}</div>' if a.detail else ""}
   {f'<ul style="font:13px/1.5 Arial,sans-serif;color:#2c3e3a;margin:8px 0 0;padding-left:18px">{lines}</ul>' if lines else ""}
   {f'<div style="font:13px/1.5 Arial,sans-serif;color:#12312c;margin-top:8px"><b>O que fazer:</b> {escape(a.action)}</div>' if a.action else ""}
  </td></tr>
 </table>
</td></tr>'''

    cards = "".join(card(a) for a in sorted(alerts, key=lambda x: -RANK[x.severity]))
    button = (f'<tr><td align="center" style="padding:12px 24px 28px"><a href="{escape(link)}" style="display:inline-block;'
              f'background:#00995d;color:#ffffff;font:700 14px Arial,sans-serif;text-decoration:none;padding:12px 26px;'
              f'border-radius:10px">Abrir o painel</a></td></tr>') if link else ""
    intro_html = (f'<tr><td style="padding:0 24px 16px;font:14px/1.5 Arial,sans-serif;color:#2c3e3a">{escape(intro)}</td></tr>'
                  if intro else "")
    return f'''<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f7f6">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f7f6"><tr><td align="center" style="padding:24px 12px">
 <table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;background:#ffffff;border-radius:16px;overflow:hidden">
  <tr><td style="background:#0a5f55;padding:18px 24px;font:700 18px Arial,sans-serif;color:#ffffff">
   <span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:#b1d34b;margin-right:8px"></span>{escape(brand.org_name)}
   <span style="font:400 12px Arial,sans-serif;color:#9fc9bb;margin-left:8px">{escape(brand.unit_name)}</span></td></tr>
  <tr><td style="background:{w["color"]};padding:22px 24px">
   <div style="font:700 12px Arial,sans-serif;letter-spacing:.1em;color:#ffffff;opacity:.9">{w["icon"]} {w["label"]}</div>
   <div style="font:700 24px/1.25 Arial,sans-serif;color:#ffffff;margin-top:6px">{escape(headline)}</div></td></tr>
  <tr><td style="height:18px"></td></tr>
  {intro_html}
  {cards}
  {button}
  <tr><td style="background:#f4f7f6;padding:14px 24px;font:12px/1.5 Arial,sans-serif;color:#6b7f7a">
   Você recebe este e-mail por estar na lista de alertas do Bilhetador. Alertas ativos são repetidos uma vez por dia,
   exceto os já reconhecidos no painel (voltam a avisar se piorarem).</td></tr>
 </table>
</td></tr></table></body></html>'''
