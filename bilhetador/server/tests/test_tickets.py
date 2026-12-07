from app.services import mailer
from tests.test_api import job, send
from tests.test_supplies_alerts import inventory


def _setup(admin, db):
    send(admin, [job(1)])
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "level_pct": 3}], status="PaperJam")
    v = admin.post("/api/v1/vendors", json={"name": "Futura Digital", "support_email": "Suporte@Futura.com.br",
                                            "cc_emails": "contrato@futura.com.br; ti@unimed.com.br",
                                            "portal_url": "https://www.futuradigitalsc.com.br/login.php", "sla_hours": 8})
    assert v.status_code == 201, v.text
    pid = admin.get("/api/v1/printers").json()[0]["id"]
    r = admin.patch(f"/api/v1/printers/{pid}", json={"vendor_id": v.json()["id"], "serial_number": " ABC123 ", "asset_tag": "PAT-77"})
    assert r.status_code == 200 and r.json()["serial_number"] == "ABC123"
    return pid, v.json()


def test_vendor_validation(admin):
    assert admin.post("/api/v1/vendors", json={"name": "X", "support_email": "ruim"}).status_code == 422
    assert admin.post("/api/v1/vendors", json={"name": "XY", "cc_emails": "a@b.com, nada"}).status_code == 422
    assert admin.post("/api/v1/vendors", json={"name": "XY", "portal_url": "javascript:alert(1)"}).status_code == 422


def test_ticket_without_smtp_is_recorded(admin, db):
    pid, _ = _setup(admin, db)
    r = admin.post("/api/v1/tickets", json={"kind": "manutencao", "printer_id": pid, "title": "Papel atolado"})
    assert r.status_code == 201, r.text
    t = r.json()
    assert t["protocol"].startswith("CH-") and t["status"] == "aberto" and t["vendor"] == "Futura Digital"
    assert "SMTP não configurado" in t["email_status"] and t["serial_number"] == "ABC123"
    assert admin.post("/api/v1/tickets", json={"kind": "insumo", "printer_id": pid, "title": "Toner"}).status_code == 422


def test_ticket_email_lifecycle_and_sla(admin, db, monkeypatch):
    pid, vendor = _setup(admin, db)
    monkeypatch.setattr("app.services.mailer.smtp_configured", lambda s: True)
    sent = []
    monkeypatch.setattr(mailer, "send_mail", lambda settings, to, subject, html, text, **kw: sent.append((to, subject, html, kw)))
    r = admin.post("/api/v1/tickets", json={"kind": "insumo", "printer_id": pid, "title": "Toner Preto em 3%",
                                            "supply_name": "Toner Preto", "quantity": 2, "priority": "urgente",
                                            "contact_name": "Maria", "cc": "gestor@unimed.com.br"})
    t = r.json()
    assert r.status_code == 201 and t["status"] == "enviado" and t["sent_at"]
    to, subject, html, kw = sent[0]
    assert to == "suporte@futura.com.br" and "URGENTE" in subject and t["protocol"] in subject and "Série ABC123" in subject
    assert set(kw["cc"]) == {"contrato@futura.com.br", "ti@unimed.com.br", "gestor@unimed.com.br"}
    assert "PAT-77" in html and "Toner Preto" in html and "3%" in html and "Maria" in html
    tid = t["id"]
    u = admin.patch(f"/api/v1/tickets/{tid}", json={"vendor_ref": "FD-9981", "status": "em_atendimento"}).json()
    assert u["vendor_ref"] == "FD-9981" and u["status"] == "em_atendimento"
    u = admin.patch(f"/api/v1/tickets/{tid}", json={"status": "resolvido", "comment": "Toner entregue"}).json()
    assert u["resolved_at"] and u["resolved_by"] == "admin"
    kinds = [e["kind"] for e in u["events"]]
    assert kinds[:2] == ["aberto", "email"] and "protocolo" in kinds and kinds.count("situacao") == 2
    lst = admin.get("/api/v1/tickets?state=resolvido").json()
    assert lst["resolved"] == 1 and lst["tickets"][0]["id"] == tid
    assert admin.get("/api/v1/tickets?q=ABC123").json()["tickets"][0]["id"] == tid
    assert admin.get(f"/api/v1/supplies/printers/{pid}").json()["tickets"][0]["vendor_ref"] == "FD-9981"
    x = admin.get("/api/v1/tickets/export?fmt=xlsx")
    assert x.status_code == 200
    assert admin.delete(f"/api/v1/vendors/{vendor['id']}").status_code == 409


def test_permission_required(client, db):
    assert client.post("/api/v1/tickets", json={"kind": "manutencao", "title": "x y z"}).status_code == 401
