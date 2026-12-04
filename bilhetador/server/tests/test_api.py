from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.models import PrintJob
from app.services.ingest import normalize_username
from tests.conftest import AGENT_KEY

NOW = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=5)


def job(record_id, **kw):
    base = {"record_id": record_id, "job_id": 7, "document": "laudo.pdf", "user": "UNIMED\\Joao.Silva",
            "client": "WS0001", "printer": "RECEPCAO-01", "pages": 3, "copies": 2, "color": False,
            "printed_at": NOW.isoformat()}
    return base | kw


def send(client, jobs, key=AGENT_KEY):
    return client.post("/api/v1/agent/jobs", json={"agent_version": "1.0.0", "jobs": jobs},
                       headers={"X-Agent-Key": key})


def test_normalize_username():
    assert normalize_username("UNIMED\\Joao.Silva") == "joao.silva"
    assert normalize_username("maria@unimed.local") == "maria"


def test_agent_requires_valid_key(client):
    assert send(client, [job(1)], key="errada").status_code == 401
    assert client.post("/api/v1/agent/jobs", json={"jobs": []}).status_code == 401


def test_ingest_is_idempotent_and_prices_jobs(client, db):
    r = send(client, [job(1), job(2, color=True, printer="COLOR-01"), job(1)])
    assert r.json() == {"accepted": 2, "duplicates": 1}
    assert send(client, [job(1), job(2)]).json() == {"accepted": 0, "duplicates": 2}
    jobs = {j.event_record_id: j for j in db.query(PrintJob).all()}
    assert jobs[1].total_pages == 6  # 3 páginas x 2 cópias
    assert jobs[1].cost == Decimal("0.4800")  # 6 x 0,08
    assert jobs[2].cost == Decimal("2.7000")  # 6 x 0,45


def test_web_requires_login(client):
    assert client.get("/api/v1/dashboard").status_code == 401
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": "errada"})
    assert r.status_code == 401


def test_login_throttling(client):
    for _ in range(10):
        client.post("/api/v1/auth/login", json={"username": "admin", "password": "x"})
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": "x"})
    assert r.status_code == 429


def test_dashboard_and_reports(admin):
    send(admin, [job(1), job(2, user="maria", color=True), job(3, user="maria")])
    d = admin.get("/api/v1/dashboard").json()
    assert d["kpis"]["jobs"] == 3
    assert d["kpis"]["pages"] == 18
    assert d["kpis"]["color_pages"] == 6
    assert d["top_users"][0]["name"] == "maria"
    assert sum(x["pages"] for x in d["daily"]) == 18
    assert d["servers"][0]["online"] is True

    rep = admin.get("/api/v1/reports/printer").json()
    assert rep["rows"][0]["pages"] == 18

    csv = admin.get("/api/v1/reports/user", params={"fmt": "csv"})
    assert csv.headers["content-type"].startswith("text/csv")
    assert "maria" in csv.text


def test_jobs_listing_filter_and_export(admin):
    send(admin, [job(1), job(2, user="maria", document="=cmd|' /C calc'!A0")])
    page = admin.get("/api/v1/jobs", params={"q": "maria"}).json()
    assert page["total"] == 1 and page["items"][0]["username"] == "maria"
    export = admin.get("/api/v1/jobs/export").text
    assert "'=cmd" in export  # neutraliza injeção de fórmula


def test_quota_status(admin):
    send(admin, [job(i, pages=10, copies=1) for i in range(1, 10)])  # 90 páginas
    users = admin.get("/api/v1/users", params={"q": "joao"}).json()["items"]
    r = admin.patch(f"/api/v1/users/{users[0]['id']}", json={"monthly_page_quota": 100})
    assert r.status_code == 200
    q = admin.get("/api/v1/quotas").json()
    assert q["users"][0]["status"] == "alerta" and q["users"][0]["pct"] == 90.0


def test_server_registration_returns_key_once(admin):
    r = admin.post("/api/v1/servers", json={"name": "printsrv02"})
    assert r.status_code == 201
    key = r.json()["api_key"]
    assert send(admin, [job(1)], key=key).json()["accepted"] == 1
    assert "api_key" not in admin.get("/api/v1/servers").json()[0]
    assert admin.post("/api/v1/servers", json={"name": "PRINTSRV02"}).status_code == 409


def test_printer_pricing_override(admin, db):
    send(admin, [job(1)])
    printer = admin.get("/api/v1/printers").json()[0]
    admin.patch(f"/api/v1/printers/{printer['id']}", json={"cost_mono": "0.05"})
    send(admin, [job(2)])
    costs = sorted(j.cost for j in db.query(PrintJob).all())
    assert costs == [Decimal("0.3000"), Decimal("0.4800")]


def test_security_headers(client):
    r = client.get("/healthz")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_printer_inventory_preserves_manual_settings(admin):
    send(admin, [job(1)])
    printer = admin.get("/api/v1/printers").json()[0]
    admin.patch(f"/api/v1/printers/{printer['id']}", json={"cost_mono": "0.05", "location": "Recepção"})
    inv = {"agent_version": "1.1.0", "printers": [
        {"name": "RECEPCAO-01", "driver": "HP Universal PCL6", "port_name": "IP_10.1.1.20",
         "host_address": "10.1.1.20", "location": "Térreo", "color_capable": True, "duplex_default": "TwoSidedLongEdge",
         "status": "Normal", "shared": True, "share_name": "RECEPCAO01"},
        {"name": "NOVA-COLOR", "color_capable": True}]}
    r = admin.post("/api/v1/agent/printers", json=inv, headers={"X-Agent-Key": AGENT_KEY})
    assert r.json() == {"printers": 2}
    printers = {p["name"]: p for p in admin.get("/api/v1/printers").json()}
    rec = printers["RECEPCAO-01"]
    assert rec["driver"] == "HP Universal PCL6" and rec["host_address"] == "10.1.1.20"
    assert rec["location"] == "Recepção" and rec["cost_mono"] == "0.0500"
    assert printers["NOVA-COLOR"]["is_color"] is True


def test_add_missing_columns_on_legacy_table(db):
    from sqlalchemy import inspect, text

    from app.db import get_engine, init_db
    with get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE printers DROP COLUMN driver"))
    init_db()
    assert "driver" in {c["name"] for c in inspect(get_engine()).get_columns("printers")}


def test_agent_scripts_are_downloadable(client):
    r = client.get("/agent/Install-Agent.ps1")
    assert r.status_code == 200 and "Install-Agent" in r.text
