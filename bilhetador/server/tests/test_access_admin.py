"""Administração de usuários: perfis próprios, sessões, política, bloqueio, prazo e verificação em duas etapas."""
import time
from datetime import UTC, datetime, timedelta

import jwt
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.main import app
from app.models import PanelAccount, PanelSession
from app.security import SESSION_COOKIE
from app.services import access as svc

PWD = "SenhaGestor#2026"
POLICY = {"password_min_length": 10, "password_mixed": False, "password_max_days": 0, "lockout_attempts": 3,
          "lockout_minutes": 15, "session_minutes": 480, "idle_minutes": 0, "require_2fa": "none"}


def login(username, password=PWD, code=None):
    c = TestClient(app)
    return c, c.post("/api/v1/auth/login", json={"username": username, "password": password, "code": code})


def account(admin, username, role="admin", **extra):
    r = admin.post("/api/v1/access/accounts", json={"username": username, "auth": "local", "password": PWD, "role": role, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def test_custom_role_spreads_to_accounts(admin):
    role = admin.post("/api/v1/access/roles", json={"name": "Almoxarifado", "permissions": ["gerir_insumos"]}).json()
    account(admin, "almox", role["key"])
    c, r = login("almox")
    assert r.json()["role_label"] == "Almoxarifado" and r.json()["permissions"] == ["gerir_insumos"]
    assert c.get("/api/v1/jobs").status_code == 403
    r = admin.put(f"/api/v1/access/roles/{role['id']}", json={"name": "Almoxarifado", "permissions": ["gerir_insumos", "ver_relatorios"]})
    assert r.json()["accounts"] == 1
    assert c.get("/api/v1/jobs").status_code == 200  # vale na hora, sem novo login
    assert admin.delete(f"/api/v1/access/roles/{role['id']}").status_code == 409
    assert admin.post("/api/v1/access/roles", json={"name": "consulta"}).status_code == 409
    assert admin.post("/api/v1/access/accounts", json={"username": "xx", "role": "r999"}).status_code == 422


def test_nobody_grants_more_than_they_have(admin):
    account(admin, "chefe")
    account(admin, "rh", "personalizado", permissions=["gerir_acessos", "ver_relatorios"])
    c, _ = login("rh")
    accounts = {a["username"]: a for a in c.get("/api/v1/access/accounts").json()}
    base = "/api/v1/access/accounts"
    assert c.post(base, json={"username": "novo", "role": "admin"}).status_code == 403
    assert c.post(base, json={"username": "novo", "role": "consulta"}).status_code == 201
    assert c.patch(f"{base}/{accounts['rh']['id']}", json={"role": "admin"}).status_code == 403
    assert c.post(f"{base}/{accounts['chefe']['id']}/password", json={"password": "OutraSenha#2026"}).status_code == 403
    assert c.delete(f"{base}/{accounts['chefe']['id']}").status_code == 403
    assert c.post(f"{base}/bulk", json={"ids": [accounts["chefe"]["id"]], "action": "deactivate"}).status_code == 403
    assert c.post("/api/v1/access/roles", json={"name": "Super", "permissions": ["ver_auditoria"]}).status_code == 403
    assert c.put("/api/v1/access/policy", json=POLICY).status_code == 403
    env = next(s for s in c.get("/api/v1/access/sessions").json() if s["kind"] == "env")
    assert c.delete(f"/api/v1/access/sessions/{env['id']}").status_code == 403


def test_scoped_manager_cannot_widen_scope(admin):
    fin = admin.post("/api/v1/departments", json={"name": "Financeiro"}).json()["id"]
    account(admin, "fin", "personalizado", permissions=["gerir_acessos", "ver_relatorios"], department_ids=[fin])
    c, _ = login("fin")
    assert c.post("/api/v1/access/accounts", json={"username": "aa", "role": "consulta"}).status_code == 403
    assert c.post("/api/v1/access/accounts", json={"username": "aa", "role": "consulta", "department_ids": [fin]}).status_code == 201


def test_sessions_can_be_closed(admin):
    acct = account(admin, "ana", "consulta")
    a, _ = login("ana")
    b, _ = login("ana")
    assert admin.get("/api/v1/access/overview").json()["online"] == 2  # admin e ana
    mine = a.get("/api/v1/auth/profile").json()["sessions"]
    assert len(mine) == 2 and sum(s["current"] for s in mine) == 1
    assert a.post("/api/v1/auth/sessions/close-others").json() == {"closed": 1}
    assert b.get("/api/v1/auth/me").status_code == 401 and a.get("/api/v1/auth/me").status_code == 200
    admin.post("/api/v1/access/accounts/bulk", json={"ids": [acct["id"]], "action": "close_sessions"})
    assert a.get("/api/v1/jobs").status_code == 401


def test_logout_kills_the_token_and_old_tokens_are_refused(admin):
    account(admin, "ana", "consulta")
    c, _ = login("ana")
    token = c.cookies[SESSION_COOKIE]
    assert c.post("/api/v1/auth/logout").status_code == 204
    other = TestClient(app, cookies={SESSION_COOKIE: token})
    assert other.get("/api/v1/auth/me").status_code == 401
    forged = jwt.encode({"sub": "admin", "role": "admin", "kind": "env"}, "test-secret-key-with-enough-length-0123456789", "HS256")
    assert TestClient(app, cookies={SESSION_COOKIE: forged}).get("/api/v1/auth/me").status_code == 401


def test_idle_session_expires(admin, db):
    account(admin, "ana", "consulta")
    c, _ = login("ana")
    admin.put("/api/v1/access/policy", json={**POLICY, "idle_minutes": 20})
    row = db.query(PanelSession).filter_by(username="ana").one()
    row.last_seen_at = datetime.now(UTC) - timedelta(minutes=21)
    db.commit()
    assert c.get("/api/v1/auth/me").status_code == 401


def test_lockout_and_unlock(admin):
    admin.put("/api/v1/access/policy", json=POLICY)
    acct = account(admin, "ana", "consulta")
    for _ in range(3):
        assert login("ana", "errada-12345")[1].status_code == 401
    assert login("ana")[1].status_code == 401
    assert admin.get("/api/v1/access/accounts").json()[0]["state"] == "bloqueado"
    assert admin.post(f"/api/v1/access/accounts/{acct['id']}/unlock").status_code == 204
    assert login("ana")[1].status_code == 200
    events = admin.get(f"/api/v1/access/accounts/{acct['id']}/activity").json()["events"]
    assert {"acesso_bloqueado", "acesso_desbloqueado", "login", "acesso_criado"} <= {e["action"] for e in events}


def test_expired_access(admin):
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    acct = account(admin, "temp", "consulta")
    c, _ = login("temp")
    admin.patch(f"/api/v1/access/accounts/{acct['id']}", json={"expires_at": past})
    assert c.get("/api/v1/jobs").status_code == 401 and login("temp")[1].status_code == 401
    r = admin.patch(f"/api/v1/access/accounts/{acct['id']}", json={"expires_at": None})
    assert r.json()["state"] == "ativo" and login("temp")[1].status_code == 200


def test_first_login_requires_new_password(admin):
    account(admin, "ana", "consulta", must_change_password=True)
    c, r = login("ana")
    assert r.json()["pending"] == "senha"
    assert c.get("/api/v1/jobs").status_code == 403 and c.get("/api/v1/me/summary").status_code == 403
    change = lambda cur, new: c.post("/api/v1/auth/password", json={"current": cur, "password": new}).status_code  # noqa: E731
    assert change("errada-12345", "NovaSenha#2026") == 422
    assert change(PWD, PWD) == 422
    assert change(PWD, "minha-ana-2026") == 422  # contém o login
    assert change(PWD, "NovaSenha#2026") == 204
    assert c.get("/api/v1/jobs").status_code == 200
    assert login("ana")[1].status_code == 401 and login("ana", "NovaSenha#2026")[1].status_code == 200


def test_policy_applies_to_new_passwords(admin):
    assert admin.put("/api/v1/access/policy", json={**POLICY, "password_min_length": 12, "password_mixed": True}).status_code == 200
    base = {"username": "bia", "auth": "local", "role": "consulta"}
    assert admin.post("/api/v1/access/accounts", json={**base, "password": "Curta#2026"}).status_code == 422
    assert admin.post("/api/v1/access/accounts", json={**base, "password": "semmaiuscula2026"}).status_code == 422
    assert admin.post("/api/v1/access/accounts", json={**base, "password": "Completa#2026x"}).status_code == 201


def test_second_factor(admin, monkeypatch):
    acct = account(admin, "ana")
    c, _ = login("ana")
    setup = c.post("/api/v1/auth/2fa/setup").json()
    assert setup["qr"].startswith("data:image/svg+xml")
    now = time.time()
    code = lambda ahead=0: svc.totp_at(setup["secret"], int(now) // 30 + ahead)  # noqa: E731
    monkeypatch.setattr(svc.time, "time", lambda: now)
    assert c.post("/api/v1/auth/2fa/enable", json={"code": code(500)}).status_code == 422
    recovery = c.post("/api/v1/auth/2fa/enable", json={"code": code()}).json()["recovery_codes"]
    assert len(recovery) == 8
    r = login("ana")[1]
    assert r.status_code == 401 and r.json()["detail"]["code"] == "2fa"
    assert login("ana", code=code())[1].status_code == 401   # o mesmo código não vale duas vezes
    assert login("ana", code=code(1))[1].status_code == 200
    assert login("ana", code=recovery[0].lower())[1].status_code == 200
    assert login("ana", code=recovery[0])[1].status_code == 401
    listed = admin.get("/api/v1/access/accounts").json()[0]
    assert listed["totp_enabled"] and "totp_secret_enc" not in listed and "password_hash" not in listed
    assert admin.post(f"/api/v1/access/accounts/{acct['id']}/reset-2fa").status_code == 204
    assert login("ana")[1].status_code == 200


def test_totp_matches_rfc_6238():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert svc.totp_at(secret, 59 // 30) == "287082"
    assert svc.totp_at(secret, 1111111109 // 30) == "081804"


def test_policy_can_require_second_factor_for_admins(admin):
    account(admin, "chefe")
    account(admin, "bia", "consulta")
    admin.put("/api/v1/access/policy", json={**POLICY, "require_2fa": "admins"})
    c, r = login("chefe")
    assert r.json()["pending"] == "2fa" and c.get("/api/v1/access/accounts").status_code == 403
    secret = c.post("/api/v1/auth/2fa/setup").json()["secret"]
    assert c.post("/api/v1/auth/2fa/enable", json={"code": svc.totp_at(secret, int(time.time()) // 30)}).status_code == 200
    assert c.get("/api/v1/access/accounts").status_code == 200
    assert login("bia")[1].json()["pending"] is None


def test_ad_wrong_password_does_not_lock(admin, monkeypatch):
    admin.put("/api/v1/access/policy", json=POLICY)
    admin.post("/api/v1/access/accounts", json={"username": "rede", "role": "consulta"})
    for _ in range(4):
        login("rede", "x")  # AD fora do ar ou senha errada
    assert admin.get("/api/v1/access/accounts").json()[0]["state"] == "ativo"


def test_last_admin_is_kept_without_env_admin(admin, monkeypatch):
    from app.config import get_settings
    a, b = account(admin, "um"), account(admin, "dois")
    monkeypatch.setattr(get_settings(), "admin_password_hash", None)
    c, _ = login("um")
    assert c.delete(f"/api/v1/access/accounts/{b['id']}").status_code == 204
    assert admin.delete(f"/api/v1/access/accounts/{a['id']}").status_code == 409
    assert c.get("/api/v1/auth/me").status_code == 200


def test_upgrade_adds_columns_to_existing_accounts(tmp_path, monkeypatch):
    from app import db as dbmod
    engine = create_engine(f"sqlite:///{tmp_path / 'antigo.db'}")
    with engine.begin() as conn:
        PanelAccount.metadata.create_all(conn)
        conn.execute(text("DROP TABLE panel_accounts"))
        conn.execute(text("CREATE TABLE panel_accounts (id INTEGER PRIMARY KEY, username VARCHAR(128), display_name VARCHAR(255), "
                          "email VARCHAR(255), auth VARCHAR(8), password_hash VARCHAR(255), role VARCHAR(16), permissions VARCHAR(512), "
                          "department_ids VARCHAR(512), active BOOLEAN, created_at TIMESTAMP, last_login_at TIMESTAMP)"))
        conn.execute(text("INSERT INTO panel_accounts (id, username, role, active) VALUES (1, 'ana', 'admin', 1)"))
        dbmod._add_missing_columns(conn)
        row = conn.execute(text("SELECT must_change_password, totp_enabled, failed_attempts FROM panel_accounts")).one()
    assert tuple(row) == (0, 0, 0)
