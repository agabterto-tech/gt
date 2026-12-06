from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from app.services import alert_config
from app.services import alerts as alerts_svc
from tests.test_supplies_alerts import inventory, smtp  # noqa: F401  (fixture)


def rec(days="0,1,2,3,4", start=7, end=19):
    return SimpleNamespace(days=days, hour_start=start, hour_end=end)


def test_in_window_business_hours_and_overnight():
    # 2026-12-07 é segunda; 13h UTC = 10h em São Paulo
    assert alert_config.in_window(rec(), datetime(2026, 12, 7, 13, tzinfo=UTC))
    assert not alert_config.in_window(rec(), datetime(2026, 12, 7, 23, tzinfo=UTC))       # 20h
    assert not alert_config.in_window(rec(), datetime(2026, 12, 6, 13, tzinfo=UTC))       # domingo
    night = rec(days="4", start=19, end=7)                                                # sexta 19h → sábado 7h
    assert alert_config.in_window(night, datetime(2026, 12, 12, 5, tzinfo=UTC))           # sábado 2h = noite de sexta
    assert not alert_config.in_window(night, datetime(2026, 12, 13, 5, tzinfo=UTC))       # domingo 2h
    assert alert_config.in_window(rec(days="6", start=0, end=24), datetime(2026, 12, 6, 13, tzinfo=UTC))


def test_window_and_min_severity_per_recipient(admin, db, smtp):  # noqa: F811
    admin.post("/api/v1/alerts/recipients", json={"email": "comercial@x.com", "topics": ["insumos"], "days": [0, 1, 2, 3, 4],
                                                  "hour_start": 7, "hour_end": 19, "critical_anytime": False})
    admin.post("/api/v1/alerts/recipients", json={"email": "plantao@x.com", "topics": ["insumos"], "min_severity": "critico"})
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "level_pct": 10}])
    sunday = datetime(2026, 12, 6, 13, tzinfo=UTC)
    with patch.object(alerts_svc, "datetime") as dt:
        dt.now.return_value = sunday
        assert alerts_svc.run_alerts(db)["emails"] == 0     # fora do horário e abaixo do mínimo
        dt.now.return_value = datetime(2026, 12, 7, 13, tzinfo=UTC)  # segunda 10h
        assert alerts_svc.run_alerts(db)["emails"] == 1
    assert [m[0] for m in smtp] == ["comercial@x.com"]
    smtp.clear()
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "level_pct": 2}])  # crítico
    with patch.object(alerts_svc, "datetime") as dt:
        dt.now.return_value = datetime(2026, 12, 7, 23, tzinfo=UTC)  # segunda 20h
        assert alerts_svc.run_alerts(db)["emails"] == 1
    assert [m[0] for m in smtp] == ["plantao@x.com"]   # comercial só recebe no horário


def test_bulk_recipients_and_rules(admin):
    r = admin.post("/api/v1/alerts/recipients/bulk", json={"emails": "a@x.com; B@x.com\nc@x.com, a@x.com",
                                                           "topics": ["estoque"], "min_severity": "critico"})
    assert r.status_code == 201 and r.json()["created"] == ["a@x.com", "b@x.com", "c@x.com"]
    again = admin.post("/api/v1/alerts/recipients/bulk", json={"emails": "a@x.com d@x.com"}).json()
    assert again == {"created": ["d@x.com"], "skipped": ["a@x.com"]}
    assert admin.post("/api/v1/alerts/recipients/bulk", json={"emails": "ok@x.com, nada"}).status_code == 422
    lst = {x["email"]: x for x in admin.get("/api/v1/alerts/recipients").json()}
    assert lst["b@x.com"]["min_severity"] == "critico" and lst["b@x.com"]["topics"] == ["estoque"]
    rid = lst["b@x.com"]["id"]
    p = admin.patch(f"/api/v1/alerts/recipients/{rid}", json={"days": [5, 6], "hour_start": 19, "hour_end": 7}).json()
    assert p["days"] == [5, 6] and p["hour_start"] == 19

    assert admin.get("/api/v1/alerts/config").json()["source"] == "env"
    assert admin.put("/api/v1/alerts/config", json={"interval_minutes": 10, "reminder_hours": 8,
                                                    "supply_warn_pct": 5, "supply_crit_pct": 10}).status_code == 422
    c = admin.put("/api/v1/alerts/config", json={"interval_minutes": 10, "reminder_hours": 8,
                                                 "supply_warn_pct": 25, "supply_crit_pct": 10}).json()
    assert c["source"] == "painel" and c["reminder_hours"] == 8
    inventory(admin, [{"name": "Toner Preto", "kind": "toner", "level_pct": 20}])
    assert admin.get("/api/v1/alerts").json()["warning"] == 1   # 20% entra no novo limite de 25%
