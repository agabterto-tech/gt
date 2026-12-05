"""Integração com Active Directory: autenticação por bind e sincronização de usuários."""
import logging
from datetime import UTC, datetime

from ldap3 import SIMPLE, SUBTREE, Connection, Server
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Department, User
from app.security import Principal, principal_from_group

log = logging.getLogger(__name__)

USER_ATTRS = ["sAMAccountName", "displayName", "mail", "department", "memberOf"]


def ad_enabled(settings: Settings) -> bool:
    return bool(settings.ldap_url and settings.ldap_base_dn)


def _server(settings: Settings) -> Server:
    return Server(settings.ldap_url, connect_timeout=5)


def _service_connection(settings: Settings) -> Connection:
    password = settings.ldap_bind_password.get_secret_value() if settings.ldap_bind_password else None
    return Connection(
        _server(settings), user=settings.ldap_bind_dn, password=password,
        authentication=SIMPLE, auto_bind=True, receive_timeout=15,
    )


def _attr(entry, name: str) -> str | None:
    value = entry[name].value if name in entry else None
    return str(value).strip() if value else None


def verify_credentials(settings: Settings, username: str, password: str) -> tuple[str, str, set[str]] | None:
    """Valida login e senha no AD. Retorna (login, nome, grupos) ou None."""
    if not ad_enabled(settings) or not password:
        return None
    sam = username.split("\\")[-1].split("@")[0]
    bind_user = f"{sam}@{settings.ldap_upn_suffix}" if settings.ldap_upn_suffix else username
    try:
        with Connection(_server(settings), user=bind_user, password=password,
                        authentication=SIMPLE, auto_bind=True, receive_timeout=10) as conn:
            conn.search(
                settings.ldap_base_dn,
                f"(&(objectClass=user)(sAMAccountName={escape_filter_chars(sam)}))",
                SUBTREE, attributes=USER_ATTRS,
            )
            if not conn.entries:
                return None
            entry = conn.entries[0]
            groups = {g.lower() for g in (entry["memberOf"].values if "memberOf" in entry else [])}
    except LDAPException as exc:
        log.info("Falha de bind LDAP para %s: %s", sam, type(exc).__name__)
        return None
    return sam.lower(), _attr(entry, "displayName") or sam, groups


def authenticate(settings: Settings, username: str, password: str) -> Principal | None:
    """Login por grupo do AD (sem conta cadastrada no painel). None = negado."""
    found = verify_credentials(settings, username, password)
    if found is None:
        return None
    return principal_for_groups(settings, *found)


def principal_for_groups(settings: Settings, sam: str, display: str, groups: set[str]) -> Principal | None:
    if settings.ldap_admin_group_dn and settings.ldap_admin_group_dn.lower() in groups:
        return principal_from_group(sam, display, "admin")
    if settings.ldap_viewer_group_dn and settings.ldap_viewer_group_dn.lower() in groups:
        return principal_from_group(sam, display, "viewer")
    return None  # usuário válido mas sem grupo autorizado


def sync_users(db: Session, settings: Settings) -> dict[str, int]:
    """Importa/atualiza usuários e setores do AD. Usuários removidos do AD são desativados."""
    if not ad_enabled(settings):
        raise RuntimeError("AD não configurado (BILHETADOR_LDAP_URL / BILHETADOR_LDAP_BASE_DN)")
    cc_attr = settings.ldap_cost_center_attr
    created = updated = 0
    seen: set[str] = set()
    departments = {d.name.lower(): d for d in db.scalars(select(Department))}
    users = {u.username: u for u in db.scalars(select(User))}
    now = datetime.now(UTC)

    with _service_connection(settings) as conn:
        entries = conn.extend.standard.paged_search(
            settings.ldap_base_dn, settings.ldap_user_filter, SUBTREE,
            attributes=["sAMAccountName", "displayName", "mail", "department", cc_attr],
            paged_size=500, generator=True,
        )
        for item in entries:
            if item.get("type") != "searchResEntry":
                continue
            attrs = item["attributes"]
            sam = (attrs.get("sAMAccountName") or "").lower()
            if not sam:
                continue
            seen.add(sam)
            dept_name = (attrs.get("department") or "").strip() or None
            raw_cc = attrs.get(cc_attr)
            cost_center = raw_cc.strip() or None if isinstance(raw_cc, str) else None
            dept = None
            if dept_name:
                dept = departments.get(dept_name.lower())
                if dept is None:
                    dept = Department(name=dept_name, cost_center=cost_center)
                    db.add(dept)
                    db.flush()
                    departments[dept_name.lower()] = dept
            user = users.get(sam)
            if user is None:
                user = User(username=sam)
                db.add(user)
                users[sam] = user
                created += 1
            else:
                updated += 1
            user.display_name = attrs.get("displayName") or user.display_name
            user.email = attrs.get("mail") or user.email
            user.cost_center = cost_center or (dept.cost_center if dept else None)
            user.department_id = dept.id if dept else user.department_id
            user.source = "ad"
            user.active = True
            user.synced_at = now

    disabled = 0
    for sam, user in users.items():
        if user.source == "ad" and sam not in seen and user.active:
            user.active = False
            disabled += 1
    db.commit()
    return {"created": created, "updated": updated, "disabled": disabled}
