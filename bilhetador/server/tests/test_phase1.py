"""Portal do usuário, reembolsos, grupos e relatórios agendados."""
from datetime import UTC, date, datetime

from fastapi.testclient import TestClient

from app.main import app
from app.models import ScheduledReport
from app.services import ad, mailer
from app.services import schedules as sched
from tests.test_api import job, send


def portal_login(monkeypatch, sam="joao.silva"):
    monkeypatch.setattr(ad, "verify_credentials", lambda s, u, p: (sam, "João Silva", set()))
    monkeypatch.setattr(ad, "principal_for_groups", lambda *a: None)
    c = TestClient(app)
    r = c.post("/api/v1/auth/login", json={"username": sam, "password": "qualquer-senha"})
    return c, r


def test_portal_shows_only_own_jobs_and_blocks_admin_areas(admin, monkeypatch):
    send(admin, [job(1), job(2, user="UNIMED\\maria")])
    me, r = portal_login(monkeypatch)
    assert r.status_code == 200, r.text
    assert r.json()["permissions"] == [] and r.json()["role"] == "usuario"
    s = me.get("/api/v1/me/summary").json()
    assert s["user"]["username"] == "joao.silva" and s["month"]["pages"] == 6
    items = me.get("/api/v1/me/jobs").json()["items"]
    assert len(items) == 1 and items[0]["can_refund"] is True
    for url in ("/api/v1/jobs", "/api/v1/users", "/api/v1/refunds", "/api/v1/audit", "/api/v1/schedules"):
        assert me.get(url).status_code == 403, url


def test_unknown_network_user_cannot_enter_portal(client, monkeypatch):
    _, r = portal_login(monkeypatch, "fulano")
    assert r.status_code == 401


def test_refund_flow_credits_balance_once(admin, monkeypatch):
    send(admin, [job(1), job(2, user="UNIMED\\maria")])
    me, _ = portal_login(monkeypatch)
    jid = me.get("/api/v1/me/jobs").json()["items"][0]["id"]
    other = [j for j in admin.get("/api/v1/jobs").json()["items"] if j["username"] == "maria"][0]["id"]
    assert me.post("/api/v1/me/refunds", json={"job_id": other, "reason": "não é meu"}).status_code == 404
    r = me.post("/api/v1/me/refunds", json={"job_id": jid, "reason": "Papel atolou"})
    assert r.status_code == 201, r.text
    assert me.post("/api/v1/me/refunds", json={"job_id": jid, "reason": "de novo"}).status_code == 409
    pend = admin.get("/api/v1/refunds?status=pendente").json()
    assert len(pend) == 1 and pend[0]["username"] == "joao.silva"
    d = admin.post(f"/api/v1/refunds/{pend[0]['id']}/decide", json={"approve": True, "comment": "ok"})
    assert d.status_code == 200 and d.json()["status"] == "aprovado"
    assert admin.post(f"/api/v1/refunds/{pend[0]['id']}/decide", json={"approve": False}).status_code == 409
    uid = d.json()["user_id"]
    hist = admin.get(f"/api/v1/users/{uid}").json()
    assert "Reembolso" in str(hist)
    assert "reembolso_aprovado" in {a["action"] for a in admin.get("/api/v1/audit").json()}


def test_groups_members_filters_and_quota(admin):
    send(admin, [job(1), job(2, user="UNIMED\\maria"), job(3, user="UNIMED\\pedro")])
    g = admin.post("/api/v1/groups", json={"name": "Enfermagem", "monthly_page_quota": 100})
    assert g.status_code == 201, g.text
    gid = g.json()["id"]
    assert admin.post("/api/v1/groups", json={"name": "Enfermagem"}).status_code == 409
    r = admin.post(f"/api/v1/groups/{gid}/members", json={"usernames": ["joao.silva", "maria", "ninguem"]}).json()
    assert r["added"] == 2 and r["not_found"] == ["ninguem"]
    assert admin.get("/api/v1/jobs", params={"group_id": gid}).json()["total"] == 2
    assert {u["username"] for u in admin.get("/api/v1/users", params={"group_id": gid}).json()["items"]} == {"joao.silva", "maria"}
    rows = admin.get("/api/v1/reports/group").json()["rows"]
    assert rows[0]["name"] == "Enfermagem" and rows[0]["pages"] == 12
    q = admin.get("/api/v1/quotas").json()["groups"]
    assert q[0]["used"] == 12 and q[0]["quota"] == 100
    pedro = [u for u in admin.get("/api/v1/users").json()["items"] if u["username"] == "pedro"][0]["id"]
    b = admin.post("/api/v1/users/bulk", json={"ids": [pedro], "action": "add_to_group", "value": str(gid)})
    assert b.status_code == 200, b.text
    assert admin.get(f"/api/v1/groups/{gid}/members").json().__len__() == 3
    assert admin.delete(f"/api/v1/groups/{gid}").status_code == 204


def test_period_for():
    assert sched.period_for("daily", date(2026, 12, 5)) == (date(2026, 12, 4), date(2026, 12, 4))
    assert sched.period_for("weekly", date(2026, 12, 5)) == (date(2026, 11, 23), date(2026, 11, 29))
    assert sched.period_for("monthly", date(2026, 12, 5)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert sched.period_for("monthly", date(2026, 1, 1)) == (date(2025, 12, 1), date(2025, 12, 31))


def test_schedule_crud_send_and_due(admin, db, monkeypatch):
    send(admin, [job(1)])
    bad = admin.post("/api/v1/schedules", json={"name": "x", "kind": "department", "recipients": ["sem-arroba"]})
    assert bad.status_code == 422
    r = admin.post("/api/v1/schedules", json={"name": "Mensal por setor", "kind": "department", "fmt": "pdf",
                                              "frequency": "monthly", "recipients": ["Gestor@Empresa.local"]})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert r.json()["recipients"] == ["gestor@empresa.local"]
    pdf = admin.get(f"/api/v1/schedules/{sid}/preview")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"

    sent = []
    monkeypatch.setattr(mailer, "smtp_configured", lambda s: True)
    monkeypatch.setattr(mailer, "send_mail", lambda s, to, subj, html, text, att=None: sent.append((to, att[0][0])))
    st = admin.post(f"/api/v1/schedules/{sid}/send").json()["status"]
    assert st.startswith("Enviado") and sent[0][0] == "gestor@empresa.local" and sent[0][1].endswith(".pdf")

    rep = db.get(ScheduledReport, sid)
    db.refresh(rep)
    rep.last_sent_at = datetime(2026, 11, 20, 12, tzinfo=UTC)
    assert sched.is_due(rep, datetime(2026, 12, 1, 8, tzinfo=sched.tz())) is True
    assert sched.is_due(rep, datetime(2026, 12, 1, 6, tzinfo=sched.tz())) is False  # antes das 7h
    rep.last_sent_at = datetime(2026, 12, 1, 11, tzinfo=UTC)
    assert sched.is_due(rep, datetime(2026, 12, 15, 8, tzinfo=sched.tz())) is False

    x = admin.post("/api/v1/schedules", json={"name": "Auditoria", "kind": "audit", "fmt": "xlsx",
                                              "frequency": "weekly", "recipients": ["seg@empresa.local"]}).json()
    assert admin.get(f"/api/v1/schedules/{x['id']}/preview").content[:2] == b"PK"
    assert admin.delete(f"/api/v1/schedules/{sid}").status_code == 204
