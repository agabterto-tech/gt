"""Modelos de dados da bilhetagem."""
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class PrintServer(Base):
    """Servidor de impressão Windows onde roda um agente coletor."""

    __tablename__ = "print_servers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str | None] = mapped_column(String(255))
    api_key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    agent_version: Mapped[str | None] = mapped_column(String(32))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    printers: Mapped[list["Printer"]] = relationship(back_populates="server")


class Department(Base):
    """Setor / centro de custo (normalmente vem do atributo `department` do AD)."""

    __tablename__ = "departments"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    cost_center: Mapped[str | None] = mapped_column(String(64))
    monthly_page_quota: Mapped[int | None] = mapped_column(Integer)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(128), unique=True)  # sAMAccountName em minúsculas
    display_name: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(255))
    cost_center: Mapped[str | None] = mapped_column(String(64))
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    monthly_page_quota: Mapped[int | None] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str] = mapped_column(String(16), default="auto")  # auto | ad
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    department: Mapped[Department | None] = relationship()


class Printer(Base):
    __tablename__ = "printers"
    __table_args__ = (UniqueConstraint("server_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    server_id: Mapped[int] = mapped_column(ForeignKey("print_servers.id"))
    name: Mapped[str] = mapped_column(String(255))
    location: Mapped[str | None] = mapped_column(String(255))
    is_color: Mapped[bool] = mapped_column(Boolean, default=False)
    # Nulo = usa o preço padrão da configuração
    cost_mono: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    cost_color: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Inventário enviado pelo agente (Get-Printer / Get-PrintConfiguration / Get-PrinterPort)
    driver: Mapped[str | None] = mapped_column(String(255))
    port_name: Mapped[str | None] = mapped_column(String(255))
    host_address: Mapped[str | None] = mapped_column(String(255))
    share_name: Mapped[str | None] = mapped_column(String(255))
    shared: Mapped[bool | None] = mapped_column(Boolean)
    comment: Mapped[str | None] = mapped_column(String(255))
    color_capable: Mapped[bool | None] = mapped_column(Boolean)
    duplex_default: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str | None] = mapped_column(String(64))
    inventory_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    server: Mapped[PrintServer] = relationship(back_populates="printers")


class PrintJob(Base):
    """Trabalho impresso. Custo e setor são gravados no momento da impressão (histórico imutável)."""

    __tablename__ = "print_jobs"
    __table_args__ = (
        UniqueConstraint("server_id", "event_record_id", name="uq_job_event"),
        Index("ix_jobs_printed_at", "printed_at"),
        Index("ix_jobs_user_printed", "user_id", "printed_at"),
        Index("ix_jobs_printer_printed", "printer_id", "printed_at"),
        Index("ix_jobs_dept_printed", "department_id", "printed_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    server_id: Mapped[int] = mapped_column(ForeignKey("print_servers.id"))
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    event_record_id: Mapped[int] = mapped_column(BigInteger)
    spool_job_id: Mapped[int | None] = mapped_column(Integer)
    document: Mapped[str | None] = mapped_column(String(255))
    client_host: Mapped[str | None] = mapped_column(String(255))
    port: Mapped[str | None] = mapped_column(String(255))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    pages: Mapped[int] = mapped_column(Integer)
    copies: Mapped[int] = mapped_column(Integer, default=1)
    total_pages: Mapped[int] = mapped_column(Integer)
    color: Mapped[bool | None] = mapped_column(Boolean)
    duplex: Mapped[bool | None] = mapped_column(Boolean)
    cost: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    printed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    printer: Mapped[Printer] = relationship()
    user: Mapped[User] = relationship()
    server: Mapped[PrintServer] = relationship()
    department: Mapped[Department | None] = relationship()


class AuditLog(Base):
    """Trilha de auditoria de alterações administrativas."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(64))
    detail: Mapped[str | None] = mapped_column(String(1024))
