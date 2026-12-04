import pytest

from app.config import get_settings
from app.services import alerts as alerts_svc
from app.services.mailer import Alert, render_html
from tests.conftest import AGENT_KEY
from tests.test_api import job, send


def inventory(admin, supplies, status="Normal", name="RECEPCAO-01"):
    body = {"agent_version": "1.2.0", "printers": [{"name": name, "location": "Térreo", "status": status, "supplies": supplies}]}
    r = admin.post("/api/v1/agent/printers", json=body, headers={"X-Agent-Key": AGENT_KEY})
    assert r.status_code == 200, r.text


@pytest.fixture()
def smtp(monkeypatch):
    """SMTP configurado e envio capturado em memória."""
    monkeypatch.setenv("BILHETADOR_SMTP_HOST", "smtp.teste.local")
    monkeypatch.setenv("BILHETADOR_PUBLIC_URL", "https://bilhetador.teste.local")
    get_settings.cache_clear()
    outbox = []
    monkeypatch.setattr(alerts_svc, "send_mail", lambda settings, to, subject, html, text: outbox.append((to, subject, html, text)))
    yield outbox
    get_settings.cache_clear()


def test_supply_levels_are_replaced_and_sorted(admin):
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "color": "preto", "level_pct": 80},
                      {"name": "Toner Ciano", "kind": "toner", "color": "ciano", "level_pct": 4},
                      {"name": "Fusor", "kind": "fusor", "level_pct": None}])
    levels = admin.get("/api/v1/supplies/levels").json()
    assert [(x["name"], x["severity"]) for x in levels] == [("Toner Ciano", "critico"), ("Fusor", "desconhecido"), ("Toner Preto", "ok")]
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "color": "preto", "level_pct": 12}])  # os demais saem
    levels = admin.get("/api/v1/supplies/levels").json()
    assert [(x["name"], x["severity"]) for x in levels] == [("Toner Preto", "atencao")]
    inventory(admin, None)  # sem a chave "supplies" o agente não mexe nos níveis
    assert len(admin.get("/api/v1/supplies/levels").json()) == 1


def test_stock_items_and_movements(admin):
    r = admin.post("/api/v1/supplies/items", json={"name": "Toner HP 26A", "kind": "toner", "quantity": 5, "min_quantity": 2})
    assert r.status_code == 201 and r.json()["quantity"] == 5 and r.json()["severity"] == "ok"
    iid = r.json()["id"]
    assert admin.post("/api/v1/supplies/items", json={"name": "Toner HP 26A"}).status_code == 409
    assert admin.post(f"/api/v1/supplies/items/{iid}/movements", json={"quantity": 0}).status_code == 422
    assert admin.post(f"/api/v1/supplies/items/{iid}/movements", json={"quantity": -9}).status_code == 409
    r = admin.post(f"/api/v1/supplies/items/{iid}/movements", json={"quantity": -3, "comment": "Troca"})
    assert r.json()["quantity"] == 2 and r.json()["severity"] == "atencao"
    send(admin, [job(1)])
    printer = admin.get("/api/v1/printers").json()[0]
    admin.post(f"/api/v1/supplies/items/{iid}/movements", json={"quantity": -2, "printer_id": printer["id"]})
    assert admin.get("/api/v1/supplies/items").json()[0]["severity"] == "critico"
    moves = admin.get("/api/v1/supplies/movements").json()
    assert moves[0]["printer"] == "RECEPCAO-01" and moves[0]["quantity"] == -2 and len(moves) == 3
    assert admin.delete(f"/api/v1/supplies/items/{iid}").status_code == 409  # tem movimentação
    vazio = admin.post("/api/v1/supplies/items", json={"name": "Papel A4", "kind": "papel"}).json()["id"]
    assert admin.delete(f"/api/v1/supplies/items/{vazio}").status_code == 204


def test_alerts_listing_rules(admin):
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "level_pct": 3}], status="PaperJam")
    admin.post("/api/v1/supplies/items", json={"name": "Cilindro", "kind": "cilindro", "quantity": 1, "min_quantity": 1})
    data = admin.get("/api/v1/alerts").json()
    titles = {(a["topic"], a["severity"]) for a in data["alerts"]}
    assert ("insumos", "critico") in titles and ("estoque", "atencao") in titles and ("impressoras", "critico") in titles
    assert data["critical"] == 2 and data["warning"] == 1 and data["smtp_configured"] is False
    assert admin.post("/api/v1/alerts/test", json={"email": "a@b.com"}).status_code == 400


def test_recipients_crud_and_validation(admin):
    assert admin.post("/api/v1/alerts/recipients", json={"email": "invalido"}).status_code == 422
    r = admin.post("/api/v1/alerts/recipients", json={"email": "Infra@Empresa.com", "topics": ["insumos"]})
    assert r.status_code == 201 and r.json()["email"] == "infra@empresa.com" and r.json()["topics"] == ["insumos"]
    assert admin.post("/api/v1/alerts/recipients", json={"email": "infra@empresa.com"}).status_code == 409
    rid = r.json()["id"]
    assert admin.patch(f"/api/v1/alerts/recipients/{rid}", json={"active": False, "topics": ["cotas", "estoque"]}).json()["topics"] == ["cotas", "estoque"]
    assert admin.delete(f"/api/v1/alerts/recipients/{rid}").status_code == 204


def test_email_dedup_escalation_resolution_and_topics(admin, db, smtp):
    admin.post("/api/v1/alerts/recipients", json={"email": "todos@x.com"})
    admin.post("/api/v1/alerts/recipients", json={"email": "so-estoque@x.com", "topics": ["estoque"]})
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "level_pct": 10}])
    admin.post("/api/v1/supplies/items", json={"name": "Toner X", "quantity": 1, "min_quantity": 2})

    assert alerts_svc.run_alerts(db) == {"alerts": 2, "due": 2, "emails": 2}
    to = {m[0]: m for m in smtp}
    assert "Toner Preto em 10%" in to["todos@x.com"][2] and "Estoque de Toner X" in to["todos@x.com"][2]
    assert "Toner Preto" not in to["so-estoque@x.com"][2] and "Toner X" in to["so-estoque@x.com"][2]
    assert to["todos@x.com"][1].startswith("[ATENÇÃO]")

    smtp.clear()
    assert alerts_svc.run_alerts(db)["emails"] == 0  # nada mudou: não repete

    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "level_pct": 2}])  # agravou para crítico
    assert alerts_svc.run_alerts(db)["emails"] == 1
    assert smtp[0][1].startswith("[CRÍTICO]") and smtp[0][0] == "todos@x.com"

    smtp.clear()
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "level_pct": 90}])  # resolvido
    assert alerts_svc.run_alerts(db)["alerts"] == 1 and smtp == []
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "level_pct": 9}])  # voltou: avisa de novo
    assert alerts_svc.run_alerts(db)["emails"] == 1


def test_test_endpoint_sends_colored_email(admin, smtp):
    assert admin.post("/api/v1/alerts/test", json={"email": "voce@x.com"}).json() == {"sent": 1}
    to, subject, html, text = smtp[0]
    assert to == "voce@x.com" and subject.startswith("[CRÍTICO]")
    assert "#d6103f" in html and "#e8710a" in html and "Abrir o painel" in html
    assert "[CRÍTICO] Toner Preto" in text


def test_email_html_escapes_content():
    html = render_html([Alert("k", "insumos", "critico", "<script>alert(1)</script>", "a & b", ["<b>x</b>"])], None)
    assert "<script>" not in html and "&lt;script&gt;" in html and "&amp; b" in html and "<b>x</b>" not in html
