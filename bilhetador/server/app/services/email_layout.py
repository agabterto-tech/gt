"""Moldura institucional dos e-mails (padrão Unimed): cabeçalho com logo, faixa de destaque e rodapé formal.

HTML em tabelas com estilos inline, compatível com Outlook, Gmail e celular. O logo vai embutido
(Content-ID "brand-logo") e é anexado por `mailer.send_mail` quando o HTML o referencia.
"""
from datetime import datetime
from html import escape

from app.services.periods import tz

LOGO_CID = "brand-logo"

# Paleta institucional
VERDE = "#00995d"
VERDE_ESCURO = "#0a5f55"
VERDE_PROFUNDO = "#063f39"
VERDE_CLARO = "#b1d34b"
VERDE_SUAVE = "#e6f5ee"
TINTA = "#12312c"
TEXTO = "#2c3e3a"
MUTED = "#6b7f7a"
LINHA = "#e3ebe8"
FONT = "'Segoe UI',Arial,Helvetica,sans-serif"


def e(value) -> str:
    return escape("" if value is None else str(value))


def layout(*, kicker: str, title: str, subtitle: str | None = None, body: str, accent: str = VERDE,
           accent_dark: str = VERDE_ESCURO, link: str | None = None, link_label: str = "Abrir o painel",
           note: str | None = None, preheader: str | None = None, no_reply: bool = True) -> str:
    from app.services.branding import load

    brand = load()
    issued = datetime.now(tz()).strftime("%d/%m/%Y às %H:%M")
    logo = (f'<img src="cid:{LOGO_CID}" alt="{e(brand.org_name)}" height="46" '
            f'style="display:block;height:46px;width:auto;max-width:220px;border:0;outline:none">'
            if brand.logo else
            f'<span style="font:800 20px/1 {FONT};color:{VERDE};letter-spacing:-.01em">{e(brand.org_name)}</span>')
    button = (f'''<tr><td align="center" style="padding:6px 32px 30px">
      <table role="presentation" cellpadding="0" cellspacing="0"><tr><td bgcolor="{VERDE}" style="border-radius:10px">
        <a href="{e(link)}" style="display:inline-block;padding:13px 30px;font:700 14px/1 {FONT};color:#ffffff;text-decoration:none;border-radius:10px">{e(link_label)} &rarr;</a>
      </td></tr></table></td></tr>''') if link else ""
    note_html = (f'<tr><td style="padding:0 32px 26px;font:12px/1.6 {FONT};color:{MUTED}">{e(note)}</td></tr>' if note else "")
    pre = (f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent">{e(preheader)}</div>'
           if preheader else "")
    return f'''<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light"><title>{e(title)}</title></head>
<body style="margin:0;padding:0;background:#eef3f1;-webkit-text-size-adjust:100%">{pre}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#eef3f1" style="background:#eef3f1">
<tr><td align="center" style="padding:28px 12px">
 <table role="presentation" width="640" cellpadding="0" cellspacing="0" style="width:100%;max-width:640px;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid {LINHA}">
  <tr><td style="height:5px;line-height:5px;font-size:0;background:{VERDE}">&nbsp;</td></tr>
  <tr><td style="padding:20px 32px 18px;border-bottom:1px solid {LINHA}">
   <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
    <td valign="middle">{logo}</td>
    <td valign="middle" align="right" style="font:700 10px/1.5 {FONT};letter-spacing:.12em;text-transform:uppercase;color:{VERDE_ESCURO}">
     {e(brand.unit_name)}<br><span style="font-weight:400;letter-spacing:.04em;color:{MUTED};text-transform:none;font-size:11px">Bilhetador · Gestão de impressão</span></td>
   </tr></table></td></tr>
  <tr><td bgcolor="{accent}" style="background:{accent};background-image:linear-gradient(135deg,{accent} 0%,{accent_dark} 100%);padding:28px 32px 26px">
   <div style="font:700 11px/1.4 {FONT};letter-spacing:.14em;text-transform:uppercase;color:{VERDE_CLARO if accent == VERDE else '#ffffff'};opacity:.95">{e(kicker)}</div>
   <div style="font:700 25px/1.25 {FONT};color:#ffffff;margin-top:6px">{e(title)}</div>
   {f'<div style="font:14px/1.5 {FONT};color:#ffffff;opacity:.9;margin-top:6px">{e(subtitle)}</div>' if subtitle else ""}
  </td></tr>
  <tr><td style="height:24px;line-height:24px;font-size:0">&nbsp;</td></tr>
  {body}
  {button}
  {note_html}
  <tr><td bgcolor="{VERDE_PROFUNDO}" style="background:{VERDE_PROFUNDO};padding:22px 32px">
   <div style="font:700 13px/1.4 {FONT};color:#ffffff">{e(brand.org_name)}</div>
   <div style="font:12px/1.5 {FONT};color:#a9cfc3">{e(brand.unit_name)}</div>
   <div style="height:1px;line-height:1px;font-size:0;background:#1d5a52;margin:12px 0">&nbsp;</div>
   <div style="font:11px/1.6 {FONT};color:#a9cfc3">
    {e(brand.footer_text) + " · " if brand.footer_text else ""}{"Mensagem automática emitida em " + issued + (". Não responda a este e-mail." if no_reply else ". Respostas a este e-mail chegam à equipe de TI.")}<br>
    Este e-mail pode conter informações confidenciais. Se você o recebeu por engano, apague-o e avise a equipe de TI.</div>
  </td></tr>
 </table>
</td></tr></table></body></html>'''


def section_title(text: str) -> str:
    return (f'<tr><td style="padding:4px 32px 10px;font:700 12px/1.4 {FONT};letter-spacing:.1em;text-transform:uppercase;'
            f'color:{VERDE_ESCURO}">{e(text)}</td></tr>')


def info_table(rows: list[tuple[str, str]]) -> str:
    cells = "".join(
        f'<tr><td style="padding:9px 14px;font:12px/1.4 {FONT};color:{MUTED};width:38%;border-bottom:1px solid {LINHA}">{e(k)}</td>'
        f'<td style="padding:9px 14px;font:600 13px/1.4 {FONT};color:{TINTA};border-bottom:1px solid {LINHA}">{e(v)}</td></tr>'
        for k, v in rows)
    return (f'<tr><td style="padding:0 32px 22px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="border:1px solid {LINHA};border-radius:10px;border-collapse:separate;overflow:hidden">{cells}</table></td></tr>')


def kpi_grid(items: list[tuple[str, str, str | None, str | None]]) -> str:
    """items = [(rótulo, valor, variação, cor da variação)] em grade de 2 colunas."""
    def tile(it):
        label, value, delta, color = it
        d = f'<div style="font:600 12px/1.3 {FONT};color:{color or MUTED};margin-top:4px">{e(delta)}</div>' if delta else ""
        return (f'<td width="50%" valign="top" style="padding:6px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
                f'style="background:{VERDE_SUAVE};border-radius:10px"><tr><td style="padding:14px 16px">'
                f'<div style="font:600 11px/1.3 {FONT};letter-spacing:.06em;text-transform:uppercase;color:{VERDE_ESCURO}">{e(label)}</div>'
                f'<div style="font:800 24px/1.2 {FONT};color:{TINTA};margin-top:4px">{e(value)}</div>{d}</td></tr></table></td>')
    rows = "".join("<tr>" + "".join(tile(x) for x in items[i:i + 2]) + ("<td></td>" if len(items[i:i + 2]) == 1 else "") + "</tr>"
                   for i in range(0, len(items), 2))
    return f'<tr><td style="padding:0 26px 18px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">{rows}</table></td></tr>'


def data_table(header: list[str], rows: list[list[str]], align: list[str]) -> str:
    th = "".join(f'<th align="{a}" style="padding:9px 12px;font:700 11px/1.3 {FONT};letter-spacing:.06em;text-transform:uppercase;'
                 f'color:#ffffff;background:{VERDE_ESCURO}">{e(h)}</th>' for h, a in zip(header, align, strict=True))
    body = "".join(
        "<tr>" + "".join(f'<td align="{a}" style="padding:9px 12px;font:13px/1.4 {FONT};color:{TEXTO};'
                         f'background:{"#ffffff" if i % 2 == 0 else "#f6faf8"};border-bottom:1px solid {LINHA}">{e(v)}</td>'
                         for v, a in zip(r, align, strict=True)) + "</tr>"
        for i, r in enumerate(rows))
    return (f'<tr><td style="padding:0 32px 22px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="border-collapse:collapse;border:1px solid {LINHA}"><tr>{th}</tr>{body}</table></td></tr>')


def paragraph(text: str) -> str:
    return f'<tr><td style="padding:0 32px 18px;font:14px/1.6 {FONT};color:{TEXTO}">{e(text)}</td></tr>'


def callout(html_inner: str, color: str = VERDE) -> str:
    return (f'<tr><td style="padding:0 32px 22px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="background:#f6faf8;border-left:4px solid {color};border-radius:8px"><tr><td style="padding:13px 16px;'
            f'font:13px/1.5 {FONT};color:{TEXTO}">{html_inner}</td></tr></table></td></tr>')
