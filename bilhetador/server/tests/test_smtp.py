from unittest.mock import patch

from app.config import get_settings
from app.models import SmtpSettings
from app.services import smtp as svc


def _login(client):
    from tests.conftest import ADMIN_PWD
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PWD})
    assert r.status_code == 200


BODY = {"host": "smtp.gmail.com", "port": 587, "security": "starttls", "username": "ti@exemplo.com.br",
        "password": "app-pass-123", "from_addr": "ti@exemplo.com.br", "from_name": "Bilhetador TI"}


def test_save_encrypts_and_becomes_effective(client, db):
    _login(client)
    assert client.get("/api/v1/alerts").json()["smtp_configured"] is False
    r = client.put("/api/v1/smtp", json=BODY)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["source"] == "painel" and out["has_password"] and "password" not in out
    db.expire_all()
    row = db.get(SmtpSettings, 1)
    assert row.password_enc and "app-pass-123" not in row.password_enc
    cfg = svc.effective(get_settings())
    assert cfg.password == "app-pass-123" and cfg.from_addr == '"Bilhetador TI" <ti@exemplo.com.br>'
    a = client.get("/api/v1/alerts").json()
    assert a["smtp_configured"] and a["smtp_source"] == "painel" and a["smtp_host"] == "smtp.gmail.com"
    # salvar sem senha mantém a anterior
    client.put("/api/v1/smtp", json={**BODY, "password": None, "port": 465, "security": "ssl"})
    cfg = svc.effective(get_settings())
    assert cfg.password == "app-pass-123" and cfg.port == 465
    assert client.delete("/api/v1/smtp").json()["source"] is None


def test_test_endpoint_reports_friendly_error(client, db):
    import smtplib
    _login(client)
    with patch("app.services.mailer.smtplib.SMTP") as m:
        inst = m.return_value
        inst.login.side_effect = smtplib.SMTPAuthenticationError(535, b"bad")
        r = client.post("/api/v1/smtp/test", json={"to": "x@exemplo.com.br", "config": BODY})
    assert r.status_code == 502 and "senha de app" in r.json()["detail"]
    with patch("app.services.mailer.smtplib.SMTP") as m:
        r = client.post("/api/v1/smtp/test", json={"to": "x@exemplo.com.br", "config": BODY})
        inst = m.return_value
        inst.starttls.assert_called_once()
        inst.login.assert_called_once_with("ti@exemplo.com.br", "app-pass-123")
    assert r.status_code == 200
    assert db.get(SmtpSettings, 1) is None  # testar não salva


def test_requires_admin_permission(client):
    r = client.get("/api/v1/smtp")
    assert r.status_code == 401
