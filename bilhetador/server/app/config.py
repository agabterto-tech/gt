"""Configuração centralizada, lida de variáveis de ambiente (prefixo BILHETADOR_)."""
from decimal import Decimal
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BILHETADOR_", env_file=".env", extra="ignore")

    # Infra
    database_url: str = "postgresql+psycopg://bilhetador:bilhetador@db:5432/bilhetador"
    timezone: str = "America/Sao_Paulo"

    # Sessão web
    secret_key: SecretStr
    jwt_ttl_minutes: int = 480
    cookie_secure: bool = True

    # Administrador local de contingência (hash gerado por `python -m app.cli hash-password`)
    admin_username: str = "admin"
    admin_password_hash: SecretStr | None = None

    # Active Directory (LDAP)
    ldap_url: str | None = None  # ex.: ldaps://dc01.empresa.local
    ldap_base_dn: str | None = None  # ex.: DC=empresa,DC=local
    ldap_bind_dn: str | None = None  # conta de serviço só-leitura
    ldap_bind_password: SecretStr | None = None
    ldap_upn_suffix: str | None = None  # ex.: empresa.local (login usuario@empresa.local)
    ldap_admin_group_dn: str | None = None
    ldap_viewer_group_dn: str | None = None
    ldap_cost_center_attr: str = "extensionAttribute1"
    ldap_user_filter: str = (
        "(&(objectCategory=person)(objectClass=user)"
        "(!(userAccountControl:1.2.840.113556.1.4.803:=2)))"
    )

    # Bilhetagem
    default_cost_mono: Decimal = Decimal("0.08")
    default_cost_color: Decimal = Decimal("0.45")
    pages_include_copies: bool = False  # True se o driver já reporta páginas x cópias no evento 307
    store_document_names: bool = True  # LGPD: False grava apenas "[oculto]"
    quota_warning_pct: int = 80
    portal_enabled: bool = True
    # Controle de impressão (filas com control_mode diferente de "off")
    control_hold_hours: int = 8          # retidas sem liberação são excluídas depois disso
    control_poll_seconds: int = 1        # intervalo de leitura das filas pelo agente de controle
    control_fail_open_seconds: int = 120  # sem resposta do servidor por esse tempo, o agente libera (não para a operação)  # usuários da rede entram para ver o próprio consumo e pedir reembolso
    # Impacto ambiental (estimativas configuráveis, por folha impressa)
    eco_sheets_per_tree: int = 8333
    eco_co2_g_per_sheet: float = 4.6
    eco_wh_per_sheet: float = 13.0
    max_batch_size: int = 500
    # Cópias das impressões: pasta (volume) onde ficam os arquivos comprimidos e criptografados.
    # Prazo, tamanho máximo e espaço mínimo livre são ajustados no painel (Segurança > Cópias das impressões).
    archive_dir: str = "/data/archive"
    # Conversão das cópias para PDF (Ghostscript/GhostPCL/GhostXPS, já incluídos na imagem Docker)
    pdf_convert_enabled: bool = True
    pdf_gs_bin: str = "gs"
    pdf_gpcl6_bin: str = "gpcl6"
    pdf_gxps_bin: str = "gxps"
    pdf_timeout_seconds: int = 120
    pdf_max_mb: int = 200

    # E-mail de alertas (SMTP). Sem SMTP_HOST os alertas aparecem só no painel.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_security: str = "starttls"  # starttls | ssl | none
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str = "Bilhetador <bilhetador@localhost>"
    public_url: str | None = None  # link usado nos e-mails, ex.: https://bilhetador.empresa.local

    # Alertas
    alerts_enabled: bool = True
    alerts_interval_minutes: int = 5
    alerts_reminder_hours: int = 24  # repete o e-mail de um alerta que continua ativo
    alert_supply_warn_pct: int = 15
    alert_supply_crit_pct: int = 5
    alert_agent_silence_minutes: int = 15
    # Portal do fornecedor: intervalo da sincronização de equipamentos e OS (0 = só manual)
    portal_sync_minutes: int = 30


@lru_cache
def get_settings() -> Settings:
    return Settings()
