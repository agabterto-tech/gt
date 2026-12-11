"""Gráficos comparativos dos relatórios: período anterior, mapa de calor e distribuições."""
from datetime import timedelta

from tests.test_api import NOW, job, send


def test_analytics_compares_periods_and_buckets(admin):
    old = (NOW - timedelta(days=40)).isoformat()
    send(admin, [job(1), job(2, user="maria", color=True, pages=30, copies=1), job(3, printed_at=old)])
    start = (NOW - timedelta(days=6)).date().isoformat()
    end = NOW.date().isoformat()
    d = admin.get("/api/v1/analytics", params={"start": start, "end": end}).json()
    assert d["kpis"]["jobs"] == 2 and d["kpis"]["pages"] == 36
    assert len(d["daily"]) == len(d["previous_daily"]) == 7
    assert sum(c["pages"] for c in d["heatmap"]) == 36
    assert all(0 <= c["hour"] <= 23 and 0 <= c["dow"] <= 6 for c in d["heatmap"])
    sizes = {s["bucket"]: s["jobs"] for s in d["sizes"]}
    assert sizes["6 a 10"] == 1 and sizes["21 a 50"] == 1
    assert len(d["monthly"]) == 12 and d["monthly"][-1]["month"] == end[:7]
    assert sum(m["pages"] for m in d["monthly"]) >= 36
    assert {u["name"] for u in d["users"]} == {"joao.silva", "maria"}
    assert all("prev_pages" in r for r in d["printers"] + d["departments"] + d["servers"])
    assert d["cost_centers"] and d["duplex"]["unknown_pages"] + d["duplex"]["simplex_pages"] + d["duplex"]["duplex_pages"] == 36


def test_analytics_respects_filters_and_login(admin, client):
    send(admin, [job(1), job(2, color=True)])
    d = admin.get("/api/v1/analytics", params={"color": "true"}).json()
    assert d["kpis"]["jobs"] == 1
    admin.post("/api/v1/auth/logout")
    assert client.get("/api/v1/analytics").status_code == 401
