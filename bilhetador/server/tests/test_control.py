"""Controle de impressão: modos da fila, regras, cota, saldo e liberação."""
from datetime import UTC, datetime, timedelta

from app.models import ControlledJob
from tests.conftest import AGENT_KEY
from tests.test_api import job, send
from tests.test_phase1 import portal_login

H = {"X-Agent-Key": AGENT_KEY}
T0 = datetime.now(UTC).replace(microsecond=0)


def qjob(n, printer="RECEPCAO-01", user="UNIMED\\joao.silva", pages=3, copies=1, color=False, document="laudo.pdf"):
    return {"printer": printer, "job_id": n, "submitted_at": (T0 + timedelta(seconds=n)).isoformat(), "user": user,
            "document": document, "client": "WS0001", "pages": pages, "copies": copies, "color": color}


def sync(client, new=(), present=()):
    r = client.post("/api/v1/agent/control/sync", headers=H, json={"agent_version": "2.0.0", "new": list(new),
                                                                     "present": [{k: j[k] for k in ("printer", "job_id", "submitted_at")} for j in present]})
    assert r.status_code == 200, r.text
    return {d["job_id"]: d for d in r.json()["decisions"]}


def printer_id(admin, name="RECEPCAO-01"):
    return next(p["id"] for p in admin.get("/api/v1/printers").json() if p["name"] == name)


def set_mode(admin, mode, name="RECEPCAO-01"):
    r = admin.patch(f"/api/v1/printers/{printer_id(admin, name)}", json={"control_mode": mode})
    assert r.status_code == 200, r.text


def test_off_queues_are_released_and_not_listed(admin):
    send(admin, [job(1)])                       # cria a impressora RECEPCAO-01
    assert admin.get("/api/v1/agent/control", headers=H).json()["queues"] == []
    assert sync(admin, [qjob(1)])[1]["action"] == "release"
    assert admin.get("/api/v1/control/jobs").json() == []


def test_monitor_only_simulates(admin):
    send(admin, [job(1)])
    set_mode(admin, "monitor")
    assert admin.get("/api/v1/agent/control", headers=H).json()["queues"] == [{"name": "RECEPCAO-01", "mode": "monitor"}]
    admin.post("/api/v1/rules", json={"name": "Sem cor", "color": "color", "action": "deny"})
    d = sync(admin, [qjob(1, color=True)])
    assert d[1]["action"] == "release"
    j = admin.get("/api/v1/control/jobs").json()[0]
    assert j["status"] == "simulated" and "bloqueada" in j["reason"]


def test_rules_deny_color_for_group_and_quota(admin):
    send(admin, [job(1), job(2, user="UNIMED\\maria")])
    set_mode(admin, "enforce")
    g = admin.post("/api/v1/groups", json={"name": "Estagiários"}).json()
    admin.post(f"/api/v1/groups/{g['id']}/members", json={"usernames": ["maria"]})
    r = admin.post("/api/v1/rules", json={"name": "Estagiário sem cor", "scope_kind": "group", "scope_id": g["id"],
                                          "color": "color", "action": "deny", "message": "Cor não liberada"})
    assert r.status_code == 201, r.text
    assert admin.post("/api/v1/rules", json={"name": "x", "scope_kind": "group"}).status_code == 422
    d = sync(admin, [qjob(1, user="UNIMED\\maria", color=True), qjob(2, user="UNIMED\\maria"), qjob(3, color=True)])
    assert d[1]["action"] == "delete" and d[1]["message"] == "Cor não liberada"
    assert d[2]["action"] == "release" and d[3]["action"] == "release"

    users = {u["username"]: u for u in admin.get("/api/v1/users").json()["items"]}
    admin.patch(f"/api/v1/users/{users['joao.silva']['id']}", json={"monthly_page_quota": 10})
    admin.post("/api/v1/rules", json={"name": "Cota", "condition": "quota_exceeded", "action": "deny", "priority": 1})
    d = sync(admin, [qjob(4, pages=2), qjob(5, pages=5)])   # já usou 6 páginas
    assert d[4]["action"] == "release" and d[5]["action"] == "delete"
    # reenvio do mesmo trabalho devolve a mesma decisão
    assert sync(admin, [qjob(5, pages=5)])[5]["action"] == "delete"


def test_release_queue_holds_until_user_releases(admin, monkeypatch, db):
    send(admin, [job(1)])
    set_mode(admin, "release")
    d = sync(admin, [qjob(7), qjob(8)])
    assert d[7]["action"] == "hold" and d[8]["action"] == "hold"
    me, _ = portal_login(monkeypatch)
    held = [x for x in me.get("/api/v1/me/held").json() if x["status"] == "held"]
    assert len(held) == 2
    j7 = next(x for x in held if x["pages"] == 3 and x["id"] == min(h["id"] for h in held))
    assert me.post(f"/api/v1/me/held/{j7['id']}/release").status_code == 200
    assert me.post(f"/api/v1/me/held/{j7['id']}/release").status_code == 409
    other = next(x for x in held if x["id"] != j7["id"])
    assert admin.post(f"/api/v1/control/jobs/{other['id']}/cancel").status_code == 200
    d = sync(admin, present=[qjob(7), qjob(8)])
    assert d[7]["action"] == "release" and d[8]["action"] == "delete"
    # retida que sumiu da fila vira "gone"; retida antiga expira
    d = sync(admin, [qjob(9), qjob(10)])
    old = db.query(ControlledJob).filter_by(spool_job_id=10).one()
    old.seen_at = datetime.now(UTC) - timedelta(hours=9)
    db.commit()
    d = sync(admin, present=[qjob(10)])
    assert d[10]["action"] == "delete"
    st = {x["id"]: x["status"] for x in admin.get("/api/v1/control/jobs").json()}
    assert sorted(st.values()) == ["cancelled", "expired", "gone", "released"]


def test_balance_rule_and_permissions(admin, monkeypatch):
    send(admin, [job(1)])
    set_mode(admin, "enforce")
    users = {u["username"]: u for u in admin.get("/api/v1/users").json()["items"]}
    admin.post(f"/api/v1/users/{users['joao.silva']['id']}/adjust", json={"amount": "0.10", "comment": "crédito"})
    admin.post("/api/v1/rules", json={"name": "Sem saldo", "condition": "no_balance", "action": "deny"})
    d = sync(admin, [qjob(1, pages=50)])
    assert d[1]["action"] == "delete"
    me, _ = portal_login(monkeypatch)
    assert me.get("/api/v1/control/jobs").status_code == 403
    assert me.post("/api/v1/rules", json={"name": "x"}).status_code == 403
