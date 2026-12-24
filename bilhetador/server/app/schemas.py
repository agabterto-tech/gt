"""Contratos de entrada/saída da API."""
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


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


class AgentSupply(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    kind: str = Field(default="outro", max_length=32)
    color: str | None = Field(default=None, max_length=16)
    level_pct: int | None = Field(default=None, ge=0, le=100)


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
    supplies: list[AgentSupply] | None = Field(default=None, max_length=64)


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
    code: str | None = Field(default=None, max_length=32)  # verificação em duas etapas


class Me(BaseModel):
    username: str
    display_name: str
    role: str
    permissions: list[str] = []
    departments: list[int] = []
    role_label: str | None = None
    pending: str | None = None  # senha | 2fa: precisa resolver antes de usar o painel


# Perfil pronto, "personalizado" ou "r<id>" (perfil criado no painel); a existência é conferida na rota
AccessRole = Annotated[str, Field(pattern=r"^(admin|gestor|operador|consulta|personalizado|r[1-9]\d{0,8})$")]


class AccountIn(BaseModel):
    username: str = Field(min_length=2, max_length=128, pattern=r"^[A-Za-z0-9._@\\-]+$")
    display_name: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    auth: Literal["ad", "local"] = "ad"
    password: str | None = Field(default=None, min_length=8, max_length=128)
    must_change_password: bool = False
    role: AccessRole = "consulta"
    permissions: list[str] = []
    department_ids: list[int] = []
    active: bool = True
    job_title: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=512)
    expires_at: AwareDatetime | None = None


class AccountUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    auth: Literal["ad", "local"] | None = None
    role: AccessRole | None = None
    permissions: list[str] | None = None
    department_ids: list[int] | None = None
    active: bool | None = None
    must_change_password: bool | None = None
    job_title: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=512)
    expires_at: AwareDatetime | None = None


class AccountBulkIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)
    action: Literal["activate", "deactivate", "set_role", "close_sessions", "require_password"]
    role: AccessRole | None = None


class RoleIn(BaseModel):
    name: str = Field(min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=255)
    permissions: list[str] = []


class PolicyIn(BaseModel):
    password_min_length: int = Field(ge=8, le=64)
    password_mixed: bool
    password_max_days: int = Field(ge=0, le=730)
    lockout_attempts: int = Field(ge=0, le=50)
    lockout_minutes: int = Field(ge=1, le=1440)
    session_minutes: int = Field(ge=15, le=10080)
    idle_minutes: int = Field(ge=0, le=1440)
    require_2fa: Literal["none", "admins", "all"]


class OwnPasswordIn(BaseModel):
    current: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=8, max_length=128)


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=255)
    monthly_page_quota: int | None = Field(default=None, ge=0, le=10_000_000)


class GroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=255)
    monthly_page_quota: int | None = Field(default=None, ge=0, le=10_000_000)


class MembersIn(BaseModel):
    usernames: list[str] = Field(default_factory=list, max_length=5000)
    user_ids: list[int] = Field(default_factory=list, max_length=5000)


class RefundIn(BaseModel):
    job_id: int
    reason: str = Field(min_length=3, max_length=255)


class DecisionIn(BaseModel):
    approve: bool
    comment: str | None = Field(default=None, max_length=255)


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    kind: Literal["department", "user", "printer", "server", "client", "day", "month", "group", "jobs", "quotas",
                  "audit"]
    fmt: Literal["pdf", "xlsx"] = "pdf"
    frequency: Literal["daily", "weekly", "monthly"] = "monthly"
    recipients: list[str] = Field(min_length=1, max_length=20)
    filters: dict[str, str] = Field(default_factory=dict)
    active: bool = True


class ScheduleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    fmt: Literal["pdf", "xlsx"] | None = None
    frequency: Literal["daily", "weekly", "monthly"] | None = None
    recipients: list[str] | None = Field(default=None, min_length=1, max_length=20)
    filters: dict[str, str] | None = None
    active: bool | None = None


class PasswordIn(BaseModel):
    password: str = Field(min_length=8, max_length=128)
    must_change_password: bool = False


class PrinterCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    server_id: int | None = None
    location: str | None = Field(default=None, max_length=255)
    is_color: bool = False
    cost_mono: Decimal | None = Field(default=None, ge=0, le=1000, decimal_places=4)
    cost_color: Decimal | None = Field(default=None, ge=0, le=1000, decimal_places=4)


class ManualJobIn(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    printer_id: int
    pages: int = Field(ge=1, le=100_000)
    copies: int = Field(default=1, ge=1, le=10_000)
    color: bool = False
    duplex: bool | None = None
    document: str | None = Field(default=None, max_length=255)
    printed_at: datetime | None = None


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
    control_mode: str = "off"
    vendor_id: int | None = None
    serial_number: str | None = None
    asset_tag: str | None = None


class PrinterUpdate(BaseModel):
    location: str | None = Field(default=None, max_length=255)
    is_color: bool | None = None
    cost_mono: Decimal | None = Field(default=None, ge=0, le=1000)
    cost_color: Decimal | None = Field(default=None, ge=0, le=1000)
    active: bool | None = None
    control_mode: Literal["off", "monitor", "enforce", "release"] | None = None
    vendor_id: int | None = None
    serial_number: str | None = Field(default=None, max_length=64)
    asset_tag: str | None = Field(default=None, max_length=64)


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
    id_number: str | None = None
    notes: str | None = None
    restricted: bool = False


class UserListItem(UserOut):
    department: str | None = None
    month_pages: int = 0
    month_cost: Decimal = Decimal(0)
    balance: Decimal | None = None


class UserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._@\\-]+$")
    display_name: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    department_id: int | None = None
    cost_center: str | None = Field(default=None, max_length=64)
    monthly_page_quota: int | None = Field(default=None, ge=0)
    id_number: str | None = Field(default=None, max_length=64)
    notes: str | None = Field(default=None, max_length=512)
    restricted: bool = False
    active: bool = True


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    department_id: int | None = None
    cost_center: str | None = Field(default=None, max_length=64)
    monthly_page_quota: int | None = Field(default=None, ge=0)
    id_number: str | None = Field(default=None, max_length=64)
    notes: str | None = Field(default=None, max_length=512)
    restricted: bool | None = None
    active: bool | None = None


class AdjustIn(BaseModel):
    amount: Decimal = Field(ge=-100000, le=100000, max_digits=12, decimal_places=2)
    comment: str | None = Field(default=None, max_length=255)


class BulkIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=5000)
    action: Literal["set_quota", "clear_quota", "activate", "deactivate", "set_department", "add_credit",
                    "set_restricted", "clear_restricted", "add_to_group", "remove_from_group"]
    value: str | None = Field(default=None, max_length=64)
    comment: str | None = Field(default=None, max_length=255)


class ImportIn(BaseModel):
    csv: str = Field(max_length=5_000_000)
    update_existing: bool = True


class DepartmentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    cost_center: str | None = Field(default=None, max_length=64)
    monthly_page_quota: int | None = Field(default=None, ge=0)


class JobOut(BaseModel):
    id: int
    printed_at: datetime
    user_id: int | None = None
    printer_id: int | None = None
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


# ---------- insumos ----------
SupplyKind = Literal["toner", "cilindro", "fusor", "papel", "tinta", "outro"]


class SupplyItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    kind: SupplyKind = "toner"
    compatible_models: str | None = Field(default=None, max_length=255)
    unit: str = Field(default="un", min_length=1, max_length=16)
    quantity: int = Field(default=0, ge=0, le=1_000_000)
    min_quantity: int = Field(default=0, ge=0, le=1_000_000)
    unit_cost: Decimal | None = Field(default=None, ge=0, le=1_000_000, max_digits=12, decimal_places=2)


class SupplyItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    kind: SupplyKind | None = None
    compatible_models: str | None = Field(default=None, max_length=255)
    unit: str | None = Field(default=None, min_length=1, max_length=16)
    min_quantity: int | None = Field(default=None, ge=0, le=1_000_000)
    unit_cost: Decimal | None = Field(default=None, ge=0, le=1_000_000, max_digits=12, decimal_places=2)
    active: bool | None = None


class SupplyItemOut(ORM):
    id: int
    name: str
    kind: str
    compatible_models: str | None
    unit: str
    quantity: int
    min_quantity: int
    unit_cost: Decimal | None
    active: bool


class MovementIn(BaseModel):
    quantity: int = Field(ge=-1_000_000, le=1_000_000, description="Positivo = entrada, negativo = saída")
    printer_id: int | None = None
    comment: str | None = Field(default=None, max_length=255)


# ---------- alertas ----------
Topic = Literal["insumos", "estoque", "cotas", "servidores", "impressoras"]


class RecipientSchedule(BaseModel):
    min_severity: Literal["atencao", "critico"] = "atencao"
    days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])  # 0=segunda ... 6=domingo
    hour_start: int = Field(default=0, ge=0, le=23)
    hour_end: int = Field(default=24, ge=1, le=24)
    critical_anytime: bool = True

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        days = sorted({d for d in v if 0 <= d <= 6})
        if not days:
            raise ValueError("Escolha ao menos um dia")
        return days


class RecipientIn(RecipientSchedule):
    email: str = Field(max_length=255, pattern=r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")
    name: str | None = Field(default=None, max_length=128)
    topics: list[Topic] = Field(default_factory=lambda: ["insumos", "estoque", "cotas", "servidores", "impressoras"])
    active: bool = True


class RecipientBulkIn(RecipientSchedule):
    emails: str = Field(min_length=3, max_length=8000)  # separados por vírgula, ponto e vírgula, espaço ou linha
    topics: list[Topic] = Field(default_factory=lambda: ["insumos", "estoque", "cotas", "servidores", "impressoras"])
    active: bool = True


class RecipientUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    topics: list[Topic] | None = None
    active: bool | None = None
    min_severity: Literal["atencao", "critico"] | None = None
    days: list[int] | None = None
    hour_start: int | None = Field(default=None, ge=0, le=23)
    hour_end: int | None = Field(default=None, ge=1, le=24)
    critical_anytime: bool | None = None


class AlertConfigIn(BaseModel):
    interval_minutes: int = Field(ge=1, le=1440)
    reminder_hours: int = Field(ge=1, le=720)
    supply_warn_pct: int = Field(ge=1, le=99)
    supply_crit_pct: int = Field(ge=0, le=98)


# ---------- controle de impressão ----------
class AgentQueuedJob(BaseModel):
    printer: str = Field(min_length=1, max_length=255)
    job_id: int = Field(ge=0)
    submitted_at: datetime
    user: str = Field(min_length=1, max_length=255)
    document: str | None = Field(default=None, max_length=512)
    client: str | None = Field(default=None, max_length=255)
    pages: int = Field(default=0, ge=0, le=1_000_000)
    copies: int = Field(default=1, ge=1, le=10_000)
    color: bool | None = None


class AgentJobRef(BaseModel):
    printer: str = Field(min_length=1, max_length=255)
    job_id: int = Field(ge=0)
    submitted_at: datetime


class AgentControlSync(BaseModel):
    agent_version: str | None = Field(default=None, max_length=32)
    new: list[AgentQueuedJob] = Field(default_factory=list, max_length=2000)
    present: list[AgentJobRef] = Field(default_factory=list, max_length=5000)


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    active: bool = True
    priority: int = Field(default=100, ge=0, le=10_000)
    scope_kind: Literal["all", "department", "group", "printer", "user"] = "all"
    scope_id: int | None = None
    condition: Literal["always", "quota_exceeded", "no_balance", "restricted"] = "always"
    color: Literal["any", "color", "mono"] = "any"
    min_pages: int | None = Field(default=None, ge=1, le=1_000_000)
    document_contains: str | None = Field(default=None, max_length=128)
    outside_hours: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")
    action: Literal["deny", "hold", "allow"] = "deny"
    message: str | None = Field(default=None, max_length=255)
