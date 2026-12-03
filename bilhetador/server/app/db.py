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
    return create_engine(url, **kwargs)


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_db() -> Iterator[Session]:
    with get_sessionmaker()() as session:
        yield session


def init_db() -> None:
    from app import models  # noqa: F401  (registra os modelos)

    engine = get_engine()
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            # Evita corrida quando vários workers sobem ao mesmo tempo
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(7262021)")
        Base.metadata.create_all(conn)
