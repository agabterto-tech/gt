"""Contratos de entrada/saída da API."""
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


# ---------- agente ----------
class AgentJob(BaseModel):
    record_id: int = Field(ge=0, description="RecordId do evento 307 (chave de idempotência)")
    job_id: int | None = None
    document: str | None = Field(default=None, max_length=2048)
    user: str = Field(min_length=1, max_length=256)
    client: str | None = Field(default=None, max_length=256)
    printer: str = Field(min_length=1, max_length=255)
    port: str | None = Field(default=None, max_length=256)
    size_bytes: int | None = Field(default=None, ge=0)
    pages: int = Field(ge=0, le=100_000)
    copies: int | None = Field(default=1, ge=1, le=10_000)
    color: bool | None = None
    duplex: bool | None = None
    printed_at: datetime


class AgentBatch(BaseModel):
    agent_version: str | None = Field(default=None, max_length=32)
    jobs: list[AgentJob]


class AgentHeartbeat(BaseModel):
    agent_version: str | None = Field(default=None, max_length=32)


class AgentPrinter(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    driver: str | None = Field(default=None, max_length=255)
    port_name: str | None = Field(default=None, max_length=255)
    host_address: str | None = Field(default=None, max_length=255)
    share_name: str | None = Field(default=None, max_length=255)
    shared: bool | None = None
    location: str | None = Field(default=None, max_length=255)
    comment: str | None = Field(default=None, max_length=255)
    color_capable: bool | None = None
    duplex_default: str | None = Field(default=None, max_length=32)
    status: str | None = Field(default=None, max_length=64)


class AgentInventory(BaseModel):
    agent_version: str | None = Field(default=None, max_length=32)
    printers: list[AgentPrinter] = Field(max_length=2000)


class IngestResult(BaseModel):
    accepted: int
    duplicates: int


# ---------- autenticação ----------
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class Me(BaseModel):
    username: str
    display_name: str
    role: str


# ---------- cadastros ----------
class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ServerOut(ORM):
    id: int
    name: str
    description: str | None
    active: bool
    agent_version: str | None
    last_seen_at: datetime | None


class ServerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    description: str | None = Field(default=None, max_length=255)


class ServerCreated(ServerOut):
    api_key: str = Field(description="Exibida apenas uma vez")


class PrinterOut(ORM):
    id: int
    server_id: int
    name: str
    location: str | None
    is_color: bool
    cost_mono: Decimal | None
    cost_color: Decimal | None
    active: bool
    driver: str | None = None
    port_name: str | None = None
    host_address: str | None = None
    share_name: str | None = None
    shared: bool | None = None
    comment: str | None = None
    color_capable: bool | None = None
    duplex_default: str | None = None
    status: str | None = None
    inventory_at: datetime | None = None


class PrinterUpdate(BaseModel):
    location: str | None = Field(default=None, max_length=255)
    is_color: bool | None = None
    cost_mono: Decimal | None = Field(default=None, ge=0, le=1000)
    cost_color: Decimal | None = Field(default=None, ge=0, le=1000)
    active: bool | None = None


class DepartmentOut(ORM):
    id: int
    name: str
    cost_center: str | None
    monthly_page_quota: int | None


class DepartmentUpsert(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    cost_center: str | None = Field(default=None, max_length=64)
    monthly_page_quota: int | None = Field(default=None, ge=0)


class UserOut(ORM):
    id: int
    username: str
    display_name: str | None
    email: str | None
    cost_center: str | None
    department_id: int | None
    monthly_page_quota: int | None
    active: bool
    source: str


class UserUpdate(BaseModel):
    monthly_page_quota: int | None = Field(default=None, ge=0)
    department_id: int | None = None


class JobOut(BaseModel):
    id: int
    printed_at: datetime
    username: str
    display_name: str | None
    department: str | None
    printer: str
    server: str
    document: str | None
    client_host: str | None
    pages: int
    copies: int
    total_pages: int
    color: bool | None
    duplex: bool | None
    cost: Decimal


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int


class Period(BaseModel):
    start: date
    end: date
