from fastapi.testclient import TestClient

from app.main import app


def test_static_is_revalidated():
    c = TestClient(app)
    assert c.get("/static/app.css").headers["cache-control"] == "no-cache"
    assert c.get("/").headers["cache-control"] == "no-cache"
