from fastapi.testclient import TestClient

from app.main import app
from tests.test_api import job, send

PWD = "SenhaGestor#2026"


def login(username, password=PWD):
    c = TestClient(app)
    r = c.post("/api/v1/auth/login", json={"username": username, "password": password})
    return c, r


def test_meta_lists_permissions_and_roles(admin):
    m = admin.get("/api/v1/access/meta").json()
    assert {"gerir_acessos", "ver_documentos"} <= {p["key"] for p in m["permissions"]}
    assert {r["key"] for r in m["roles"]} >= {"admin", "gestor", "operador", "consulta", "personalizado"}


def test_scoped_manager_sees_only_own_department(admin, client):
    fin = admin.post("/api/v1/departments", json={"name": "Financeiro"}).json()
    send(admin, [job(1, user="ana"), job(2, user="bia")])
    users = {u["username"]: u for u in admin.get("/api/v1/users").json()["items"]}
    admin.patch(f"/api/v1/users/{users['ana']['id']}", json={"department_id": fin["id"]})
    r = admin.post("/api/v1/access/accounts", json={"username": "gestor.fin", "auth": "local", "password": PWD,
                                                    "role": "gestor", "department_ids": [fin["id"]]})
    assert r.status_code == 201, r.text
    assert r.json()["permissions"] == sorted(["ver_relatorios", "ver_documentos", "gerir_usuarios", "gerir_saldo", "gerir_reembolsos"])

    g, resp = login("gestor.fin")
    assert resp.status_code == 200 and resp.json()["departments"] == [fin["id"]]
    assert [u["username"] for u in g.get("/api/v1/users").json()["items"]] == ["ana"]
    assert g.get(f"/api/v1/users/{users['bia']['id']}").status_code == 404
    jobs = g.get("/api/v1/jobs").json()
    # a impressão da Ana foi registrada antes de ela entrar no setor: o setor é gravado na hora da impressão
    assert jobs["total"] == 0
    send(admin, [job(3, user="ana")])
    assert g.get("/api/v1/jobs").json()["total"] == 1
    assert g.get("/api/v1/access/accounts").status_code == 403
    assert g.post("/api/v1/servers", json={"name": "X1"}).status_code == 403


def test_viewer_cannot_see_document_names_and_revocation_is_immediate(admin):
    send(admin, [job(1, document="Folha de pagamento.xlsx")])
    acct = admin.post("/api/v1/access/accounts", json={"username": "consulta1", "auth": "local", "password": PWD,
                                                       "role": "consulta"}).json()
    v, _ = login("consulta1")
    item = v.get("/api/v1/jobs").json()["items"][0]
    assert item["document"] is None
    assert v.get(f"/api/v1/jobs/{item['id']}").json()["document"] is None
    assert v.patch(f"/api/v1/users/{item['user_id']}", json={"notes": "x"}).status_code == 403
    admin.patch(f"/api/v1/access/accounts/{acct['id']}", json={"active": False})
    assert v.get("/api/v1/jobs").status_code == 401
    assert login("consulta1")[1].status_code == 401


def test_custom_permissions_and_wrong_password(admin):
    admin.post("/api/v1/access/accounts", json={"username": "almox", "auth": "local", "password": PWD,
                                                "role": "personalizado", "permissions": ["gerir_insumos"]})
    assert login("almox", "errada-123456")[1].status_code == 401
    a, _ = login("almox")
    assert a.post("/api/v1/supplies/items", json={"name": "Toner X"}).status_code == 201
    assert a.get("/api/v1/jobs").status_code == 403
    assert admin.post("/api/v1/access/accounts", json={"username": "x", "permissions": ["voar"]}).status_code == 422
    assert admin.post("/api/v1/access/accounts", json={"username": "loc", "auth": "local"}).status_code == 422


def test_manual_printer_and_manual_job(admin):
    send(admin, [job(1, user="ana")])
    p = admin.post("/api/v1/printers", json={"name": "COPIADORA-RH", "is_color": True, "cost_color": "0.50"})
    assert p.status_code == 201, p.text
    r = admin.post("/api/v1/jobs/manual", json={"username": "ana", "printer_id": p.json()["id"], "pages": 10,
                                                "copies": 2, "color": True, "document": "Apostila"})
    assert r.status_code == 201, r.text
    assert r.json()["total_pages"] == 20 and float(r.json()["cost"]) == 10.0
    detail = admin.get(f"/api/v1/jobs/{r.json()['id']}").json()
    assert detail["manual"] is True and detail["server"] == "MANUAL"
    assert admin.post("/api/v1/jobs/manual", json={"username": "ninguem", "printer_id": p.json()["id"],
                                                   "pages": 1}).status_code == 422
    assert all(s["name"] != "MANUAL" for s in admin.get("/api/v1/dashboard").json()["servers"])
    assert admin.post("/api/v1/servers", json={"name": "manual"}).status_code == 409


def test_cannot_lock_yourself_out(admin):
    acct = admin.post("/api/v1/access/accounts", json={"username": "chefe", "auth": "local", "password": PWD,
                                                       "role": "admin"}).json()
    c, _ = login("chefe")
    assert c.patch(f"/api/v1/access/accounts/{acct['id']}", json={"active": False}).status_code == 409
    assert c.delete(f"/api/v1/access/accounts/{acct['id']}").status_code == 409
