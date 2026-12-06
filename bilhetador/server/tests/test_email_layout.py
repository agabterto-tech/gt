from email.message import EmailMessage

from app.models import ScheduledReport
from app.services import mailer, schedules
from app.services.email_layout import LOGO_CID
from app.services.mailer import Alert, render_html
from tests.test_api import NOW, job, send


def test_alert_email_uses_institutional_layout():
    html = render_html([Alert("k", "insumos", "critico", "Toner Preto em 3% — X", "Toner", action="Trocar agora")], "https://p/#alertas")
    assert "Unimed São Carlos" in html and "TI - Infraestrutura, Redes e Operações" in html
    assert "Toner nas impressoras" in html and "O que fazer:" in html and "Não responda" in html
    assert f"cid:{LOGO_CID}" not in html  # sem logo cadastrado, usa o nome em texto


def test_report_email_has_summary_and_embeds_logo(admin, db):
    from tests.test_branding import png
    assert admin.post("/api/v1/branding/logo", content=png(), headers={"Content-Type": "image/png"}).status_code == 200
    send(admin, [job(1, pages=10), job(2, pages=5)])
    rep = ScheduledReport(name="Consumo por setor", kind="department", frequency="monthly", fmt="pdf",
                          recipients="a@x.com", created_by="admin", filters="{}", active=True)
    day = NOW.date()
    start, end = day.replace(day=1), day
    data = schedules.summary_data(db, rep, start, end)
    html = schedules._html(rep, start, end, None, filename="r.pdf", size=2048, data=data)
    assert "Resumo do período" in html and "Páginas impressas" in html and "r.pdf (PDF, 2 KB)" in html
    assert f"cid:{LOGO_CID}" in html
    msg = EmailMessage()
    msg.set_content("t")
    msg.add_alternative(html, subtype="html")
    mailer._embed_logo(msg, html)
    types = [p.get_content_type() for p in msg.walk()]
    assert "multipart/related" in types and "image/png" in types
