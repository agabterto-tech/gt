"""Alertas com histórico, reconhecimento e fichas de impressora e item."""
from datetime import UTC, datetime, timedelta

from app.models import AlertIncident, AlertState, SupplyReading
from app.routers.supplies import forecast
from app.services.alerts import run_alerts
from tests.conftest import AGENT_KEY
from tests.test_api import job, send

H = {"X-Agent-Key": AGENT_KEY}


def inventory(client, level, status="Normal"):
    return client.post("/api/v1/agent/printers", headers=H, json={"agent_version": "1.2.0", "printers": [{
        "name": "RECEPCAO-01", "driver": "HP LaserJet M402", "status": status, "location": "Recepção",
        "supplies": [{"name": "Toner Preto", "kind": "toner", "color": "preto", "level_pct": level}]}]})


def test_incident_lifecycle_ack_and_history(admin, db):
    send(admin, [job(1)])
    assert inventory(admin, 4, "PaperJam").status_code == 200
    run_alerts(db)
    cur = admin.get("/api/v1/alerts").json()
    toner = next(a for a in cur["alerts"] if a["topic"] == "insumos")
    assert toner["ref_kind"] == "printer" and toner["action"] and toner["first_seen"]
    jam = next(a for a in cur["alerts"] if a["topic"] == "impressoras")
    assert "papel atolado" in jam["action"].lower() or "atolado" in jam["title"]
    r = admin.post("/api/v1/alerts/ack", json={"key": toner["key"], "comment": "Chamado 123"})
    assert r.status_code == 200 and r.json()["acknowledged_by"] == "admin"
    assert admin.get("/api/v1/alerts").json()["acknowledged"] == 1
    # reconhecido não gera lembrete; resolvido fecha a ocorrência
    st = db.get(AlertState, toner["key"])
    db.refresh(st)
    st.last_sent = datetime.now(UTC) - timedelta(days=2)
    db.commit()
    assert run_alerts(db)["due"] == 1   # só o papel atolado (sem SMTP, nada é enviado de verdade)
    inventory(admin, 90, "PaperJam")
    run_alerts(db)
    hist = admin.get("/api/v1/alerts/history").json()
    done = next(h for h in hist if h["topic"] == "insumos")
    assert done["resolved_at"] and done["acknowledged_by"] == "admin" and done["ack_comment"] == "Chamado 123"
    assert admin.get("/api/v1/alerts/history?state=open").json()[0]["topic"] == "impressoras"
    pdf = admin.get("/api/v1/alerts/history/export?fmt=pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    assert admin.post("/api/v1/alerts/ack", json={"key": "nao:existe"}).status_code == 404


def test_printer_health_forecast_and_item_detail(admin, db):
    send(admin, [job(1)])
    inventory(admin, 80)
    pid = admin.get("/api/v1/printers").json()[0]["id"]
    base = datetime.now(UTC) - timedelta(days=10)
    db.query(SupplyReading).delete()
    for d in range(10):
        db.add(SupplyReading(printer_id=pid, name="Toner Preto", level_pct=80 - d * 5, at=base + timedelta(days=d)))
    db.commit()
    item = admin.post("/api/v1/supplies/items", json={"name": "Toner HP 26A", "kind": "toner", "compatible_models": "M402, M426",
                                                       "unit": "un", "quantity": 10, "min_quantity": 2, "unit_cost": "300"}).json()
    admin.post(f"/api/v1/supplies/items/{item['id']}/movements", json={"quantity": -3, "printer_id": pid, "comment": "Troca"})
    h = admin.get(f"/api/v1/supplies/printers/{pid}").json()
    sup = h["supplies"][0]
    assert sup["pct_per_day"] == 5.0 and 7 <= sup["days_left"] <= 10 and len(sup["history"]) >= 10
    assert h["printer"]["driver"] == "HP LaserJet M402" and h["compatible_stock"][0]["name"] == "Toner HP 26A"
    assert h["movements"][0]["quantity"] == -3 and h["usage"]["pages_30d"] == 6
    d = admin.get(f"/api/v1/supplies/items/{item['id']}/detail").json()
    assert d["out_90d"] == 3 and d["coverage_days"] == 210 and d["printers"][0]["quantity"] == 3
    assert d["stock_value"] == 2100.0


def test_forecast_detects_refill():
    t = datetime(2026, 1, 1, tzinfo=UTC)
    pts = [(t, 20), (t + timedelta(days=1), 10), (t + timedelta(days=2), 100), (t + timedelta(days=4), 96)]
    f = forecast(pts)
    assert f["last_refill"] == t + timedelta(days=2) and f["pct_per_day"] == 2.0 and f["days_left"] == 48.0
    assert forecast([(t, 50)])["days_left"] is None
