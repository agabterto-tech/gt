"""Regras gerais dos alertas: as do painel (tabela alert_config) têm prioridade sobre o .env."""
import time
from dataclasses import dataclass
from datetime import datetime

from app.config import Settings, get_settings
from app.services.periods import tz


@dataclass(frozen=True)
class AlertRules:
    interval_minutes: int
    reminder_hours: int
    supply_warn_pct: int
    supply_crit_pct: int
    source: str  # painel | env


_cache: tuple[float, AlertRules] | None = None
_TTL = 30.0


def invalidate() -> None:
    global _cache
    _cache = None


def current(settings: Settings | None = None) -> AlertRules:
    """Regras efetivas, com cache curto (são lidas a cada insumo listado)."""
    global _cache
    if _cache is not None and time.monotonic() - _cache[0] < _TTL:
        return _cache[1]
    from app.db import get_sessionmaker
    from app.models import AlertConfig

    settings = settings or get_settings()
    rules = AlertRules(settings.alerts_interval_minutes, settings.alerts_reminder_hours,
                       settings.alert_supply_warn_pct, settings.alert_supply_crit_pct, "env")
    try:
        with get_sessionmaker()() as db:
            row = db.get(AlertConfig, 1)
            if row is not None:
                rules = AlertRules(row.interval_minutes, row.reminder_hours, row.supply_warn_pct, row.supply_crit_pct, "painel")
    except Exception:  # noqa: BLE001  (tabela ainda inexistente)
        pass
    _cache = (time.monotonic(), rules)
    return rules


def in_window(recipient, when: datetime) -> bool:
    """O destinatário recebe neste momento? Dias 0=segunda..6=domingo; faixa [início, fim) que pode virar a noite."""
    local = when.astimezone(tz())
    days = {int(d) for d in (recipient.days or "").split(",") if d.strip().isdigit()}
    start, end = recipient.hour_start or 0, recipient.hour_end if recipient.hour_end is not None else 24
    if start == end or (start == 0 and end == 24):
        hour_ok = True
    elif start < end:
        hour_ok = start <= local.hour < end
    else:  # ex.: 19h às 7h
        hour_ok = local.hour >= start or local.hour < end
    # numa faixa que vira a noite, a madrugada pertence ao dia em que começou
    day = local.weekday()
    if start > end and local.hour < end:
        day = (day - 1) % 7
    return hour_ok and day in days
