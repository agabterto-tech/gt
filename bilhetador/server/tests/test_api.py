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


def test_user_crud_and_delete_rules(admin):
    dept = admin.post("/api/v1/departments", json={"name": "Faturamento", "cost_center": "CC1"}).json()
    r = admin.post("/api/v1/users", json={"username": "UNIMED\\Ana.Souza", "display_name": "Ana Souza",
                                          "department_id": dept["id"], "monthly_page_quota": 200})
    assert r.status_code == 201 and r.json()["username"] == "ana.souza" and r.json()["source"] == "manual"
    assert admin.post("/api/v1/users", json={"username": "ana.souza"}).status_code == 409
    assert admin.post("/api/v1/users", json={"username": "x", "department_id": 999}).status_code == 422
    uid = r.json()["id"]
    r = admin.patch(f"/api/v1/users/{uid}", json={"email": "ana@x.com", "notes": "  teste ", "monthly_page_quota": None})
    assert r.json()["email"] == "ana@x.com" and r.json()["notes"] == "teste" and r.json()["monthly_page_quota"] is None
    send(admin, [job(1, user="ana.souza")])
    assert admin.delete(f"/api/v1/users/{uid}").status_code == 409  # tem histórico
    assert admin.patch(f"/api/v1/users/{uid}", json={"active": False}).json()["active"] is False
    other = admin.post("/api/v1/users", json={"username": "sem.historico"}).json()
    assert admin.delete(f"/api/v1/users/{other['id']}").status_code == 204


def test_user_list_filters_and_detail(admin):
    send(admin, [job(1, user="ana", pages=10, copies=1), job(2, user="bia", pages=3, copies=1)])
    page = admin.get("/api/v1/users", params={"sort": "pages"}).json()
    assert [u["username"] for u in page["items"]] == ["ana", "bia"] and page["items"][0]["month_pages"] == 10
    assert admin.get("/api/v1/users", params={"q": "bi"}).json()["total"] == 1
    uid = page["items"][0]["id"]
    admin.patch(f"/api/v1/users/{uid}", json={"monthly_page_quota": 10})
    assert admin.get("/api/v1/users", params={"quota": "exceeded"}).json()["total"] == 1
    d = admin.get(f"/api/v1/users/{uid}").json()
    assert d["month"]["pages"] == 10 and d["recent_jobs"][0]["total_pages"] == 10 and len(d["daily"]) == 30


def test_balance_ledger_debits_only_after_first_credit(admin):
    send(admin, [job(1, user="carla", pages=100, copies=1)])  # 8,00 antes do 1º crédito: não conta
    uid = admin.get("/api/v1/users", params={"q": "carla"}).json()["items"][0]["id"]
    assert admin.get(f"/api/v1/users/{uid}").json()["user"]["balance"] is None
    assert admin.post(f"/api/v1/users/{uid}/adjust", json={"amount": "0"}).status_code == 422
    assert admin.post(f"/api/v1/users/{uid}/adjust", json={"amount": "20.00", "comment": "Recarga"}).status_code == 201
    send(admin, [job(2, user="carla", pages=50, copies=1, printed_at=(datetime.now(UTC) + timedelta(minutes=1)).isoformat())])
    d = admin.get(f"/api/v1/users/{uid}").json()
    assert d["user"]["balance"] == "16.00"  # 20,00 - 50 x 0,08
    assert d["transactions"][0]["comment"] == "Recarga"
    assert admin.get("/api/v1/users", params={"q": "carla"}).json()["items"][0]["balance"] == "16.00"


def test_bulk_actions_and_csv_import_export(admin):
    send(admin, [job(1, user="u1"), job(2, user="u2"), job(3, user="u3")])
    ids = [u["id"] for u in admin.get("/api/v1/users").json()["items"]]
    assert admin.post("/api/v1/users/bulk", json={"ids": ids, "action": "set_quota", "value": "300"}).json() == {"affected": 3}
    assert admin.post("/api/v1/users/bulk", json={"ids": ids, "action": "set_quota", "value": "abc"}).status_code == 422
    assert all(u["monthly_page_quota"] == 300 for u in admin.get("/api/v1/users").json()["items"])
    admin.post("/api/v1/users/bulk", json={"ids": ids[:1], "action": "deactivate"})
    assert admin.get("/api/v1/users", params={"active": "false"}).json()["total"] == 1
    admin.post("/api/v1/users/bulk", json={"ids": ids, "action": "add_credit", "value": "10,50", "comment": "Bônus"})
    assert admin.get(f"/api/v1/users/{ids[0]}").json()["user"]["balance"] == "10.50"

    csv = "usuario;nome;email;setor;cota;credito\nnovo.user;Novo User;n@x.com;Jurídico;150;5,00\nu1;Renomeado;;;;\n;sem login;;;;\nruim;Ruim;;;abc;\n"
    res = admin.post("/api/v1/users/import", json={"csv": csv}).json()
    assert res["created"] == 1 and res["updated"] == 1 and len(res["errors"]) == 2
    novo = admin.get("/api/v1/users", params={"q": "novo.user"}).json()["items"][0]
    assert novo["department"] == "Jurídico" and novo["monthly_page_quota"] == 150 and novo["balance"] == "5.00"
    assert admin.post("/api/v1/users/import", json={"csv": "foo,bar\n1,2"}).json()["errors"]
    out = admin.get("/api/v1/users/export").text
    assert "novo.user" in out and out.startswith("﻿usuario;nome")


def test_department_edit_delete_and_viewer_cannot_write(admin, client):
    d = admin.post("/api/v1/departments", json={"name": "Temp"}).json()
    assert admin.patch(f"/api/v1/departments/{d['id']}", json={"monthly_page_quota": 50}).json()["monthly_page_quota"] == 50
    assert admin.patch(f"/api/v1/departments/{d['id']}", json={"name": None}).status_code == 422
    uid = admin.post("/api/v1/users", json={"username": "lotado", "department_id": d["id"]}).json()["id"]
    assert admin.delete(f"/api/v1/departments/{d['id']}").status_code == 204
    assert admin.get(f"/api/v1/users/{uid}").json()["user"]["department_id"] is None
    client.cookies.clear()
    assert client.post("/api/v1/users", json={"username": "x"}).status_code == 401


def test_job_filters_apply_to_jobs_dashboard_and_reports(admin):
    send(admin, [job(1, pages=1, copies=1), job(2, user="maria", color=True, pages=10, copies=1, printer="COLOR-01",
                                                  document="Relatorio Anual.pdf", client="WS0099"),
                 job(3, user="maria", pages=4, copies=1)])
    by_color = admin.get("/api/v1/jobs", params={"color": "true"}).json()
    assert by_color["total"] == 1 and by_color["items"][0]["printer"] == "COLOR-01"
    assert admin.get("/api/v1/jobs", params={"min_pages": 5}).json()["total"] == 1
    assert admin.get("/api/v1/jobs", params={"max_pages": 4}).json()["total"] == 2
    assert admin.get("/api/v1/jobs", params={"document": "relatorio"}).json()["total"] == 1
    assert admin.get("/api/v1/jobs", params={"client_host": "ws0099"}).json()["total"] == 1
    top = admin.get("/api/v1/jobs", params={"sort": "pages"}).json()["items"][0]
    assert top["total_pages"] == 10
    d = admin.get("/api/v1/dashboard", params={"color": "true"}).json()
    assert d["kpis"]["jobs"] == 1 and d["kpis"]["pages"] == 10
    rep = admin.get("/api/v1/reports/user", params={"min_pages": 5}).json()["rows"]
    assert [r["name"] for r in rep] == ["maria"]
    assert admin.get("/api/v1/jobs", params={"min_pages": -1}).status_code == 422


def test_audit_filters(admin):
    admin.post("/api/v1/departments", json={"name": "Financeiro"})
    assert admin.get("/api/v1/audit/actions").json()
    rows = admin.get("/api/v1/audit", params={"q": "financeiro"}).json()
    assert all("financeiro" in (r["detail"] or "").lower() for r in rows)
    assert admin.get("/api/v1/audit", params={"actor": "naoexiste"}).json() == []


def test_user_list_filters(admin):
    send(admin, [job(1, pages=10, copies=1), job(2, user="maria", pages=1, copies=1)])
    assert admin.get("/api/v1/users", params={"min_pages": 5}).json()["total"] == 1
    assert admin.get("/api/v1/users", params={"max_pages": 5}).json()["total"] >= 1
    assert admin.get("/api/v1/users", params={"restricted": "true"}).json()["total"] == 0
    assert admin.get("/api/v1/users", params={"quota": "nearing"}).status_code == 200
    assert admin.get("/api/v1/users", params={"source": "xx"}).status_code == 422


def test_system_status_like_papercut_dashboard(admin):
    send(admin, [job(1, pages=10, copies=1), job(2, pages=4, copies=1, duplex=True, client="WS0002")])
    st = admin.get("/api/v1/status").json()
    assert st["status"]["pages_today"] == 14 and st["status"]["total_pages"] == 14
    assert st["status"]["active_clients_today"] == 2 and st["status"]["printers"] >= 1
    assert st["environment"]["sheets"] == 12  # 4 páginas em frente e verso = 2 folhas
    assert len(st["last30"]) == 30 and st["last30"][-1]["pages"] == 14
    assert sum(p["pages_today"] for p in st["printers"]) == 14
    assert len(st["activity"]) == 2
