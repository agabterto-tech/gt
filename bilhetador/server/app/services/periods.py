"""Períodos no fuso local e agrupamento por dia independente do banco."""
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.config import get_settings


def tz() -> ZoneInfo:
    return ZoneInfo(get_settings().timezone)


def local_range(start: date, end: date) -> tuple[datetime, datetime]:
    """Converte [start, end] (datas locais, inclusivas) em intervalo UTC semiaberto."""
    zone = tz()
    lo = datetime.combine(start, time.min, zone).astimezone(UTC)
    hi = datetime.combine(end + timedelta(days=1), time.min, zone).astimezone(UTC)
    return lo, hi


def month_bounds(day: date) -> tuple[date, date]:
    first = day.replace(day=1)
    next_month = (first + timedelta(days=32)).replace(day=1)
    return first, next_month - timedelta(days=1)


def today_local() -> date:
    return datetime.now(tz()).date()


def local_day(db: Session, column: ColumnElement) -> ColumnElement:
    """Expressão SQL que extrai a data local de um timestamp UTC."""
    if db.get_bind().dialect.name == "postgresql":
        return func.date(func.timezone(get_settings().timezone, column))
    # SQLite (testes/demonstração): aplica o deslocamento atual do fuso
    offset = datetime.now(tz()).utcoffset() or timedelta()
    hours = int(offset.total_seconds() // 3600)
    return func.date(column, f"{hours:+d} hours")


def local_hour_dow(db: Session, column: ColumnElement) -> tuple[ColumnElement, ColumnElement]:
    """Hora (0-23) e dia da semana (0 = domingo) locais de um timestamp UTC, para o mapa de calor."""
    if db.get_bind().dialect.name == "postgresql":
        local = func.timezone(get_settings().timezone, column)
        return func.extract("hour", local), func.extract("dow", local)
    offset = datetime.now(tz()).utcoffset() or timedelta()
    shift = f"{int(offset.total_seconds() // 3600):+d} hours"
    return func.strftime("%H", column, shift), func.strftime("%w", column, shift)
