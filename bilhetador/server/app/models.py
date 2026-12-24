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
    LargeBinary,
    Numeric,
    String,
    Text,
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
    source: Mapped[str] = mapped_column(String(16), default="auto")  # auto | ad | manual
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    id_number: Mapped[str | None] = mapped_column(String(64))  # matrícula / cartão
    notes: Mapped[str | None] = mapped_column(String(512))
    restricted: Mapped[bool] = mapped_column(Boolean, default=False)  # sem saldo, não imprime (fase 2)
    balance_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow)

    department: Mapped[Department | None] = relationship()


class BalanceTransaction(Base):
    """Razão de créditos do usuário. Saldo = soma dos lançamentos - custo das impressões desde balance_since."""

    __tablename__ = "balance_transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    comment: Mapped[str | None] = mapped_column(String(255))
    actor: Mapped[str] = mapped_column(String(128))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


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
    # Controle de impressão: off | monitor (só simula) | enforce (aplica regras) | release (retém até liberar)
    control_mode: Mapped[str] = mapped_column(String(10), default="off", server_default="off")
    # Contrato de outsourcing: fornecedor, nº de série e patrimônio (usados nos chamados)
    vendor_id: Mapped[int | None] = mapped_column(Integer)
    serial_number: Mapped[str | None] = mapped_column(String(64))
    asset_tag: Mapped[str | None] = mapped_column(String(64))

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


class PrinterSupply(Base):
    """Nível de um insumo dentro da impressora (toner, cilindro, fusor...), lido por SNMP pelo agente."""

    __tablename__ = "printer_supplies"
    __table_args__ = (UniqueConstraint("printer_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(32), default="outro")  # toner|cilindro|fusor|residuo|tinta|outro
    color: Mapped[str | None] = mapped_column(String(16))  # preto|ciano|magenta|amarelo
    level_pct: Mapped[int | None] = mapped_column(Integer)  # None = desconhecido
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    printer: Mapped[Printer] = relationship()


class SupplyItem(Base):
    """Item do estoque de insumos (ex.: Toner HP 26A, papel A4)."""

    __tablename__ = "supply_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    kind: Mapped[str] = mapped_column(String(32), default="toner")  # toner|cilindro|fusor|papel|outro
    compatible_models: Mapped[str | None] = mapped_column(String(255))
    unit: Mapped[str] = mapped_column(String(16), default="un")
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    min_quantity: Mapped[int] = mapped_column(Integer, default=0)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SupplyMovement(Base):
    """Entrada (+) ou saída (-) de estoque; saída pode registrar a impressora que recebeu a troca."""

    __tablename__ = "supply_movements"

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("supply_items.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id"))
    comment: Mapped[str | None] = mapped_column(String(255))
    actor: Mapped[str] = mapped_column(String(128))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    item: Mapped[SupplyItem] = relationship()
    printer: Mapped[Printer | None] = relationship()


class AlertRecipient(Base):
    __tablename__ = "alert_recipients"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    name: Mapped[str | None] = mapped_column(String(128))
    topics: Mapped[str] = mapped_column(String(128), default="insumos,estoque,cotas,servidores,impressoras")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Quando recebe: gravidade mínima, dias (0=segunda ... 6=domingo) e faixa de horário local [início, fim)
    min_severity: Mapped[str] = mapped_column(String(10), default="atencao", server_default="atencao")
    days: Mapped[str] = mapped_column(String(20), default="0,1,2,3,4,5,6", server_default="0,1,2,3,4,5,6")
    hour_start: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    hour_end: Mapped[int] = mapped_column(Integer, default=24, server_default="24")
    critical_anytime: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")


class AlertDelivery(Base):
    """Último envio de cada alerta para cada destinatário (respeita o horário de cada um)."""

    __tablename__ = "alert_delivery"

    key: Mapped[str] = mapped_column(String(190), primary_key=True)
    recipient_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    severity: Mapped[str] = mapped_column(String(16))
    last_sent: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AlertConfig(Base):
    """Regras gerais de envio configuradas pelo painel (linha única, id=1). Sem linha, vale o .env."""

    __tablename__ = "alert_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    interval_minutes: Mapped[int] = mapped_column(Integer)
    reminder_hours: Mapped[int] = mapped_column(Integer)
    supply_warn_pct: Mapped[int] = mapped_column(Integer)
    supply_crit_pct: Mapped[int] = mapped_column(Integer)
    updated_by: Mapped[str | None] = mapped_column(String(128))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AlertState(Base):
    """Estado de cada alerta ativo, para não reenviar e-mail a cada verificação."""

    __tablename__ = "alert_state"

    key: Mapped[str] = mapped_column(String(190), primary_key=True)
    severity: Mapped[str] = mapped_column(String(16))
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_sent: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notify_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Reconhecido: alguém já está tratando; suspende lembretes (agravamento ainda avisa)
    acknowledged_by: Mapped[str | None] = mapped_column(String(128))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ack_comment: Mapped[str | None] = mapped_column(String(255))
    incident_id: Mapped[int | None] = mapped_column(Integer)


class AlertIncident(Base):
    """Histórico de ocorrências: quando abriu, agravou, foi reconhecida e resolvida."""

    __tablename__ = "alert_incidents"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(190), index=True)
    topic: Mapped[str] = mapped_column(String(16), index=True)
    severity: Mapped[str] = mapped_column(String(16))          # pior severidade atingida
    title: Mapped[str] = mapped_column(String(255))
    detail: Mapped[str | None] = mapped_column(String(512))
    ref_kind: Mapped[str | None] = mapped_column(String(16))    # printer | server | item | department
    ref_id: Mapped[int | None] = mapped_column(Integer)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[str | None] = mapped_column(String(128))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ack_comment: Mapped[str | None] = mapped_column(String(255))
    notify_count: Mapped[int] = mapped_column(Integer, default=0)


class SupplyReading(Base):
    """Histórico das leituras de nível (para tendência e previsão de troca)."""

    __tablename__ = "supply_readings"
    __table_args__ = (Index("ix_supply_readings_printer_at", "printer_id", "at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id"))
    name: Mapped[str] = mapped_column(String(255))
    level_pct: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PanelAccount(Base):
    """Acesso ao painel: perfil, permissões e escopo de setores (vazio = todos)."""

    __tablename__ = "panel_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(128), unique=True)
    display_name: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(255))
    auth: Mapped[str] = mapped_column(String(8), default="ad")  # ad | local
    password_hash: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="consulta")
    permissions: Mapped[str] = mapped_column(String(512), default="")
    department_ids: Mapped[str] = mapped_column(String(512), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    job_title: Mapped[str | None] = mapped_column(String(128))
    notes: Mapped[str | None] = mapped_column(String(512))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # acesso temporário
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_secret_enc: Mapped[str | None] = mapped_column(String(255))
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    recovery_codes: Mapped[str | None] = mapped_column(String(1024))  # JSON com os hashes ainda não usados


class CustomRole(Base):
    """Perfil criado no painel. As contas guardam uma cópia das permissões, atualizada junto com o perfil."""

    __tablename__ = "panel_roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str | None] = mapped_column(String(255))
    permissions: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PanelSession(Base):
    """Sessão aberta no painel ou no portal; revogar aqui derruba o acesso na próxima requisição."""

    __tablename__ = "panel_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_id: Mapped[str] = mapped_column(String(64), unique=True)
    username: Mapped[str] = mapped_column(String(128), index=True)
    kind: Mapped[str] = mapped_column(String(8))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[str | None] = mapped_column(String(128))


class AccessPolicy(Base):
    """Política de segurança das contas (linha única, id=1)."""

    __tablename__ = "access_policy"

    id: Mapped[int] = mapped_column(primary_key=True)
    password_min_length: Mapped[int] = mapped_column(Integer, default=10)
    password_mixed: Mapped[bool] = mapped_column(Boolean, default=False)
    password_max_days: Mapped[int] = mapped_column(Integer, default=0)   # 0 = não vence
    lockout_attempts: Mapped[int] = mapped_column(Integer, default=8)    # 0 = não bloqueia
    lockout_minutes: Mapped[int] = mapped_column(Integer, default=15)
    session_minutes: Mapped[int] = mapped_column(Integer, default=480)
    idle_minutes: Mapped[int] = mapped_column(Integer, default=0)        # 0 = sem limite de inatividade
    require_2fa: Mapped[str] = mapped_column(String(8), default="none")  # none | admins | all


class UserGroup(Base):
    """Grupo de usuários (além do setor): cota própria, filtros e relatórios por grupo."""

    __tablename__ = "user_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str | None] = mapped_column(String(255))
    monthly_page_quota: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GroupMember(Base):
    __tablename__ = "user_group_members"
    __table_args__ = (UniqueConstraint("group_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("user_groups.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class RefundRequest(Base):
    """Pedido de reembolso de uma impressão (atolou, saiu errado...). Aprovado vira crédito no saldo."""

    __tablename__ = "refund_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("print_jobs.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    reason: Mapped[str] = mapped_column(String(255))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(12), default="pendente")  # pendente | aprovado | recusado
    requested_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_by: Mapped[str | None] = mapped_column(String(128))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_comment: Mapped[str | None] = mapped_column(String(255))


class ScheduledReport(Base):
    """Relatório enviado por e-mail periodicamente (PDF ou Excel)."""

    __tablename__ = "scheduled_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(24))          # department, user, printer, ..., jobs, quotas, audit
    fmt: Mapped[str] = mapped_column(String(8), default="pdf")
    frequency: Mapped[str] = mapped_column(String(10), default="monthly")  # daily | weekly | monthly
    recipients: Mapped[str] = mapped_column(String(1024))
    filters: Mapped[str] = mapped_column(String(1024), default="{}")       # JSON com filtros do extrato
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(255))


class PrintRule(Base):
    """Regra de impressão avaliada quando o trabalho chega numa fila controlada."""

    __tablename__ = "print_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    priority: Mapped[int] = mapped_column(Integer, default=100)        # menor = avaliada primeiro
    scope_kind: Mapped[str] = mapped_column(String(12), default="all")  # all | department | group | printer | user
    scope_id: Mapped[int | None] = mapped_column(Integer)
    condition: Mapped[str] = mapped_column(String(20), default="always")  # always | quota_exceeded | no_balance | restricted
    color: Mapped[str] = mapped_column(String(6), default="any")       # any | color | mono
    min_pages: Mapped[int | None] = mapped_column(Integer)
    document_contains: Mapped[str | None] = mapped_column(String(128))
    outside_hours: Mapped[str | None] = mapped_column(String(11))      # "07:00-19:00": vale fora dessa janela
    action: Mapped[str] = mapped_column(String(8), default="deny")     # deny | hold | allow
    message: Mapped[str | None] = mapped_column(String(255))
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ControlledJob(Base):
    """Trabalho visto na fila antes de imprimir: decisão tomada, retenção e liberação."""

    __tablename__ = "controlled_jobs"
    __table_args__ = (UniqueConstraint("server_id", "printer_name", "spool_job_id", "submitted_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    server_id: Mapped[int] = mapped_column(ForeignKey("print_servers.id"))
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id"))
    printer_name: Mapped[str] = mapped_column(String(255))
    spool_job_id: Mapped[int] = mapped_column(Integer)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    username: Mapped[str] = mapped_column(String(128))
    document: Mapped[str | None] = mapped_column(String(512))
    client_host: Mapped[str | None] = mapped_column(String(255))
    pages: Mapped[int] = mapped_column(Integer, default=0)
    color: Mapped[bool | None] = mapped_column(Boolean)
    cost: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=0)
    mode: Mapped[str] = mapped_column(String(10))
    # held (aguardando) | released | allowed | denied | cancelled | expired | gone | simulated
    status: Mapped[str] = mapped_column(String(10), index=True)
    reason: Mapped[str | None] = mapped_column(String(255))
    rule_id: Mapped[int | None] = mapped_column(Integer)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_by: Mapped[str | None] = mapped_column(String(128))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Branding(Base):
    """Identidade institucional impressa nos relatórios (linha única, id=1)."""

    __tablename__ = "branding"

    id: Mapped[int] = mapped_column(primary_key=True)
    org_name: Mapped[str] = mapped_column(String(128))
    unit_name: Mapped[str] = mapped_column(String(160))
    footer_text: Mapped[str | None] = mapped_column(String(255))
    logo: Mapped[bytes | None] = mapped_column(LargeBinary)
    logo_mime: Mapped[str | None] = mapped_column(String(32))
    updated_by: Mapped[str | None] = mapped_column(String(128))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SmtpSettings(Base):
    """Servidor de e-mail configurado pelo painel (linha única, id=1). Tem prioridade sobre o .env."""

    __tablename__ = "smtp_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer, default=587)
    security: Mapped[str] = mapped_column(String(10), default="starttls")  # starttls | ssl | none
    username: Mapped[str | None] = mapped_column(String(255))
    password_enc: Mapped[str | None] = mapped_column(Text)  # Fernet, chave derivada da SECRET_KEY
    from_addr: Mapped[str] = mapped_column(String(255))
    updated_by: Mapped[str | None] = mapped_column(String(128))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Vendor(Base):
    """Fornecedor do contrato de impressão (outsourcing): para onde vão os chamados e pedidos de insumo."""

    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    support_email: Mapped[str | None] = mapped_column(String(255))
    cc_emails: Mapped[str | None] = mapped_column(String(512))  # cópia, separados por vírgula
    phone: Mapped[str | None] = mapped_column(String(64))
    portal_url: Mapped[str | None] = mapped_column(String(255))
    contract: Mapped[str | None] = mapped_column(String(128))
    sla_hours: Mapped[int | None] = mapped_column(Integer)
    notes: Mapped[str | None] = mapped_column(String(512))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ServiceTicket(Base):
    """Chamado de manutenção ou pedido de insumo aberto ao fornecedor."""

    __tablename__ = "service_tickets"
    __table_args__ = (Index("ix_tickets_status", "status", "opened_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))  # manutencao | insumo
    priority: Mapped[str] = mapped_column(String(10), default="normal")  # normal | urgente
    status: Mapped[str] = mapped_column(String(16), default="aberto")
    # aberto | enviado | em_atendimento | resolvido | cancelado
    printer_id: Mapped[int | None] = mapped_column(Integer, index=True)
    vendor_id: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    supply_name: Mapped[str | None] = mapped_column(String(128))
    quantity: Mapped[int | None] = mapped_column(Integer)
    contact_name: Mapped[str | None] = mapped_column(String(128))
    contact_phone: Mapped[str | None] = mapped_column(String(64))
    alert_key: Mapped[str | None] = mapped_column(String(190))
    vendor_ref: Mapped[str | None] = mapped_column(String(64))  # protocolo do fornecedor
    opened_by: Mapped[str] = mapped_column(String(128))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_status: Mapped[str | None] = mapped_column(String(255))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(String(128))
    # Integração com o portal do fornecedor: contador informado e resultado do envio pelo portal
    meter: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(40))  # código mostrado no painel da impressora
    portal_status: Mapped[str | None] = mapped_column(String(255))


class TicketEvent(Base):
    """Linha do tempo do chamado (abertura, envio, mudança de situação, comentários)."""

    __tablename__ = "ticket_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(Integer, index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    actor: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(20))  # aberto | email | situacao | comentario | protocolo
    note: Mapped[str | None] = mapped_column(String(1000))


class PortalAccount(Base):
    """Login de uma sede no portal do cliente do fornecedor (senha criptografada com Fernet)."""

    __tablename__ = "portal_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int | None] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(128), unique=True)  # ex.: Matriz, Hospital, Carlos Botelho
    base_url: Mapped[str] = mapped_column(String(255))
    username: Mapped[str] = mapped_column(String(255))
    password_enc: Mapped[str] = mapped_column(Text)
    requester_email: Mapped[str | None] = mapped_column(String(255))  # e-mail do solicitante nas OS abertas pelo Bilhetador
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(255))
    updated_by: Mapped[str | None] = mapped_column(String(128))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PortalEquipment(Base):
    """Equipamento como aparece no portal do fornecedor, ligado à impressora do Bilhetador pelo nº de série."""

    __tablename__ = "portal_equipment"
    __table_args__ = (UniqueConstraint("account_id", "remote_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    remote_id: Mapped[int] = mapped_column(Integer)
    serial: Mapped[str] = mapped_column(String(64), index=True)
    brand: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    location: Mapped[str | None] = mapped_column(String(255))
    asset_tag: Mapped[str | None] = mapped_column(String(64))
    is_color: Mapped[bool] = mapped_column(Boolean, default=False)
    printer_id: Mapped[int | None] = mapped_column(Integer, index=True)
    link_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    gone: Mapped[bool] = mapped_column(Boolean, default=False)  # sumiu da lista do portal


class PortalOrder(Base):
    """Ordem de serviço lida do portal (para acompanhar o andamento sem abrir o site)."""

    __tablename__ = "portal_orders"
    __table_args__ = (UniqueConstraint("account_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    status_text: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    model: Mapped[str | None] = mapped_column(String(128))
    location: Mapped[str | None] = mapped_column(String(255))
    equipment_remote_id: Mapped[int | None] = mapped_column(Integer)
    printer_id: Mapped[int | None] = mapped_column(Integer, index=True)
    ticket_id: Mapped[int | None] = mapped_column(Integer)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ArchiveSettings(Base):
    """Arquivo de cópias das impressões (linha única, id=1): rodízio por dias, desligado por padrão."""

    __tablename__ = "archive_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    retention_days: Mapped[int] = mapped_column(Integer, default=30)
    max_file_mb: Mapped[int] = mapped_column(Integer, default=50)
    min_free_gb: Mapped[int] = mapped_column(Integer, default=5)
    last_purge_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_purge_files: Mapped[int | None] = mapped_column(Integer)
    last_purge_bytes: Mapped[int | None] = mapped_column(BigInteger)
    updated_by: Mapped[str | None] = mapped_column(String(128))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ArchivedCopy(Base):
    """Cópia do arquivo de spool de um trabalho, comprimida e criptografada em disco.

    O registro do trabalho (print_jobs) nunca é apagado pelo rodízio: só a cópia some depois do prazo.
    """

    __tablename__ = "archived_copies"
    __table_args__ = (Index("ix_archived_stored_at", "stored_at"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("print_jobs.id"), unique=True)
    server_id: Mapped[int] = mapped_column(ForeignKey("print_servers.id"))
    rel_path: Mapped[str] = mapped_column(String(128))       # relativo à pasta do arquivo; nome aleatório
    file_format: Mapped[str] = mapped_column(String(16))     # emf | pcl | postscript | pdf | xps | outro
    size_bytes: Mapped[int] = mapped_column(BigInteger)      # tamanho original do spool
    stored_bytes: Mapped[int] = mapped_column(BigInteger)    # ocupado em disco (comprimido + criptografado)
    sha256: Mapped[str] = mapped_column(String(64))          # do arquivo original, para conferência
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    download_count: Mapped[int] = mapped_column(Integer, default=0)
    # PDF gerado no servidor para visualizar no navegador (o original continua guardado)
    pdf_status: Mapped[str | None] = mapped_column(String(12))  # None=na fila | convertendo | ok | falhou | indisponivel
    pdf_rel_path: Mapped[str | None] = mapped_column(String(128))
    pdf_bytes: Mapped[int | None] = mapped_column(BigInteger)
    pdf_error: Mapped[str | None] = mapped_column(String(255))
    pdf_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    view_count: Mapped[int] = mapped_column(Integer, default=0)
