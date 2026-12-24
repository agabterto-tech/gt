"""Engine e sessão do SQLAlchemy."""
from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    url = get_settings().database_url
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(conn, _record):  # WAL: leituras do painel não bloqueiam a coleta
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=10000")
            cur.close()

    return engine


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_db() -> Iterator[Session]:
    with get_sessionmaker()() as session:
        yield session


# Colunas adicionadas após a 1ª versão: create_all não altera tabelas existentes.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "users": {
        "id_number": "VARCHAR(64)", "notes": "VARCHAR(512)", "restricted": "BOOLEAN DEFAULT FALSE",
        "balance_since": "TIMESTAMP WITH TIME ZONE", "created_at": "TIMESTAMP WITH TIME ZONE",
    },
    "printers": {
        "driver": "VARCHAR(255)", "port_name": "VARCHAR(255)", "host_address": "VARCHAR(255)",
        "share_name": "VARCHAR(255)", "shared": "BOOLEAN", "comment": "VARCHAR(255)",
        "color_capable": "BOOLEAN", "duplex_default": "VARCHAR(32)", "status": "VARCHAR(64)",
        "inventory_at": "TIMESTAMP WITH TIME ZONE", "control_mode": "VARCHAR(10) DEFAULT 'off' NOT NULL",
        "vendor_id": "INTEGER", "serial_number": "VARCHAR(64)", "asset_tag": "VARCHAR(64)",
    },
    "alert_recipients": {
        "min_severity": "VARCHAR(10) DEFAULT 'atencao' NOT NULL", "days": "VARCHAR(20) DEFAULT '0,1,2,3,4,5,6' NOT NULL",
        "hour_start": "INTEGER DEFAULT 0 NOT NULL", "hour_end": "INTEGER DEFAULT 24 NOT NULL",
        "critical_anytime": "BOOLEAN DEFAULT TRUE NOT NULL",
    },
    "service_tickets": {"meter": "INTEGER", "portal_status": "VARCHAR(255)", "error_code": "VARCHAR(40)"},
    "archived_copies": {
        "pdf_status": "VARCHAR(12)", "pdf_rel_path": "VARCHAR(128)", "pdf_bytes": "BIGINT", "pdf_error": "VARCHAR(255)",
        "pdf_at": "TIMESTAMP WITH TIME ZONE", "view_count": "INTEGER DEFAULT 0 NOT NULL",
    },
    "panel_accounts": {
        "job_title": "VARCHAR(128)", "notes": "VARCHAR(512)", "expires_at": "TIMESTAMP WITH TIME ZONE",
        "must_change_password": "BOOLEAN DEFAULT FALSE NOT NULL", "password_changed_at": "TIMESTAMP WITH TIME ZONE",
        "failed_attempts": "INTEGER DEFAULT 0 NOT NULL", "locked_until": "TIMESTAMP WITH TIME ZONE",
        "totp_enabled": "BOOLEAN DEFAULT FALSE NOT NULL", "totp_secret_enc": "VARCHAR(255)", "totp_last_step": "BIGINT",
        "recovery_codes": "VARCHAR(1024)",
    },
    "alert_state": {
        "notify_count": "INTEGER DEFAULT 0 NOT NULL", "acknowledged_by": "VARCHAR(128)",
        "acknowledged_at": "TIMESTAMP WITH TIME ZONE", "ack_comment": "VARCHAR(255)", "incident_id": "INTEGER",
    },
}


def _add_missing_columns(conn) -> None:
    from sqlalchemy import inspect

    inspector = inspect(conn)
    for table, columns in _ADDED_COLUMNS.items():
        existing = {c["name"] for c in inspector.get_columns(table)}
        for name, ddl in columns.items():
            if name not in existing:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db() -> None:
    from app import models  # noqa: F401  (registra os modelos)

    engine = get_engine()
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            # Evita corrida quando vários workers sobem ao mesmo tempo
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(7262021)")
        Base.metadata.create_all(conn)
        _add_missing_columns(conn)
