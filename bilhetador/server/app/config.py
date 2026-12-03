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
    max_batch_size: int = 500


@lru_cache
def get_settings() -> Settings:
    return Settings()
