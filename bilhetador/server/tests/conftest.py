import os
import tempfile

import pytest

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["BILHETADOR_DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ["BILHETADOR_SECRET_KEY"] = "test-secret-key-with-enough-length-0123456789"
os.environ["BILHETADOR_COOKIE_SECURE"] = "false"
os.environ["BILHETADOR_ALERTS_ENABLED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, get_engine, get_sessionmaker, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import PrintServer  # noqa: E402
from app.security import hash_api_key, hash_password  # noqa: E402

ADMIN_PWD = "SenhaForte#2026"
os.environ["BILHETADOR_ADMIN_PASSWORD_HASH"] = hash_password(ADMIN_PWD)
AGENT_KEY = "blt_test_agent_key"


@pytest.fixture()
def db():
    Base.metadata.drop_all(get_engine())
    init_db()
    from app.routers import auth
    auth._attempts.clear()
    from app.services import alert_config
    alert_config.invalidate()
    with get_sessionmaker()() as session:
        session.add(PrintServer(name="PRINTSRV01", api_key_hash=hash_api_key(AGENT_KEY)))
        session.commit()
        yield session


@pytest.fixture()
def client(db):
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def admin(client):
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PWD})
    assert r.status_code == 200, r.text
    return client
