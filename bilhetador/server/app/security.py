"""Hash de senhas/chaves, sessão JWT e dependências de autorização."""
import hashlib
import hmac
import secrets
from dataclasses import dataclass, replace
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import AuditLog, CustomRole, PanelAccount, PanelSession, PrintServer
from app.services import access as access_svc

SESSION_COOKIE = "bilhetador_session"
JWT_ALG = "HS256"

# Permissões do painel. A chave é gravada no banco; o texto aparece na tela de acessos.
PERMISSIONS: dict[str, str] = {
    "ver_relatorios": "Ver painel, extrato, relatórios e cotas",
    "ver_documentos": "Ver o nome dos documentos impressos",
    "ver_copias": "Ver e baixar cópias das impressões (cada acesso fica na auditoria)",
    "gerir_usuarios": "Criar, editar e importar usuários e cotas",
    "gerir_saldo": "Lançar créditos e débitos de saldo",
    "lancar_impressoes": "Lançar impressões manuais (copiadoras, avulsas)",
    "gerir_impressoras": "Cadastrar impressoras e tarifas",
    "gerir_setores": "Cadastrar setores e centros de custo",
    "gerir_insumos": "Gerir insumos e estoque",
    "gerir_alertas": "Gerir alertas e destinatários de e-mail",
    "abrir_chamados": "Abrir chamados e pedidos de insumo ao fornecedor",
    "gerir_servidores": "Cadastrar servidores e chaves de agente",
    "gerir_reembolsos": "Aprovar ou recusar pedidos de reembolso",
    "gerir_grupos": "Criar grupos de usuários e definir membros",
    "agendar_relatorios": "Agendar relatórios por e-mail",
    "liberar_impressoes": "Liberar ou cancelar impressões retidas de qualquer usuário",
    "gerir_regras": "Criar regras de impressão e ligar o controle nas filas",
    "ver_auditoria": "Ver a auditoria",
    "gerir_acessos": "Gerir acessos ao painel e permissões",
}
# Agrupamento usado na tela de edição das contas e dos perfis
PERMISSION_GROUPS: list[tuple[str, tuple[str, ...]]] = [
    ("Consulta e relatórios", ("ver_relatorios", "ver_documentos", "agendar_relatorios")),
    ("Pessoas e cotas", ("gerir_usuarios", "gerir_grupos", "gerir_setores", "gerir_saldo", "gerir_reembolsos")),
    ("Impressão", ("gerir_impressoras", "gerir_regras", "liberar_impressoes", "lancar_impressoes")),
    ("Suprimentos e suporte", ("gerir_insumos", "gerir_alertas", "abrir_chamados", "gerir_servidores")),
    ("Segurança", ("gerir_acessos", "ver_auditoria", "ver_copias")),
]
ROLE_PRESETS: dict[str, tuple[str, frozenset[str]]] = {
    "admin": ("Administrador", frozenset(PERMISSIONS)),
    "gestor": ("Gestor de setor", frozenset({"ver_relatorios", "ver_documentos", "gerir_usuarios", "gerir_saldo",
                                             "gerir_reembolsos"})),
    "operador": ("Operador de impressão", frozenset({"ver_relatorios", "gerir_impressoras", "gerir_insumos",
                                                     "gerir_alertas", "lancar_impressoes", "liberar_impressoes",
                                                     "abrir_chamados"})),
    "consulta": ("Consulta", frozenset({"ver_relatorios"})),
    "personalizado": ("Personalizado", frozenset()),
}


def role_label(db: Session, role: str) -> str:
    if role in ROLE_PRESETS:
        return ROLE_PRESETS[role][0]
    row = db.get(CustomRole, int(role[1:])) if role[:1] == "r" and role[1:].isdigit() else None
    return row.name if row else role


def account_permissions(acct: PanelAccount) -> frozenset[str]:
    if acct.role in ROLE_PRESETS and acct.role != "personalizado":
        return ROLE_PRESETS[acct.role][1]
    return frozenset(p for p in acct.permissions.split(",") if p in PERMISSIONS)


def account_departments(acct: PanelAccount) -> tuple[int, ...]:
    return tuple(int(x) for x in acct.department_ids.split(",") if x.strip().isdigit())

_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


# ---------- senhas (scrypt, stdlib) ----------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    # Separador ":" (sem "$") para não sofrer interpolação no .env do Docker Compose
    return f"scrypt:{salt.hex()}:{digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, salt_hex, digest_hex = encoded.replace("$", ":").split(":")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), **_SCRYPT)
    return hmac.compare_digest(digest.hex(), digest_hex)


# ---------- chaves de API dos agentes ----------
def new_api_key() -> str:
    return "blt_" + secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    # Chave de alta entropia: SHA-256 é suficiente e permite busca indexada.
    return hashlib.sha256(key.encode()).hexdigest()


def get_agent_server(
    x_agent_key: Annotated[str | None, Header()] = None,
    db: Session = Depends(get_db),
) -> PrintServer:
    if not x_agent_key:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Chave do agente ausente")
    server = db.scalar(select(PrintServer).where(PrintServer.api_key_hash == hash_api_key(x_agent_key)))
    if server is None or not server.active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Chave do agente inválida")
    return server


# ---------- sessão web ----------
@dataclass(frozen=True)
class Principal:
    username: str
    display_name: str
    role: str
    permissions: frozenset[str] = frozenset(PERMISSIONS)
    departments: tuple[int, ...] = ()   # vazio = todos os setores
    kind: str = "env"                   # env (admin do .env) | acct (conta do painel) | group (grupo do AD) | self
    session_id: int | None = None
    pending: str | None = None          # senha | 2fa: o painel só abre depois de resolver

    def can(self, perm: str) -> bool:
        return perm in self.permissions


def principal_from_account(acct: PanelAccount) -> Principal:
    return Principal(acct.username, acct.display_name or acct.username, acct.role,
                     account_permissions(acct), account_departments(acct), "acct")


def principal_self(username: str, display: str) -> Principal:
    """Usuário comum da rede: só o portal com o próprio consumo."""
    return Principal(username, display, "usuario", frozenset(), (), "self")


def principal_from_group(username: str, display: str, role: str) -> Principal:
    preset = "admin" if role == "admin" else "consulta"
    return Principal(username, display, preset, ROLE_PRESETS[preset][1], (), "group")


def issue_token(principal: Principal, session: PanelSession) -> str:
    settings = get_settings()
    payload = {
        "jti": session.token_id,
        "sub": principal.username,
        "name": principal.display_name,
        "role": principal.role,
        "kind": principal.kind,
        "iat": session.created_at,
        "exp": session.expires_at,
    }
    return jwt.encode(payload, settings.secret_key.get_secret_value(), algorithm=JWT_ALG)


def session_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    """Sessão válida, mesmo com troca de senha ou ativação das duas etapas pendente (só para as rotas da própria conta)."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Não autenticado")
    try:
        data = jwt.decode(token, get_settings().secret_key.get_secret_value(), algorithms=[JWT_ALG])
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessão inválida ou expirada") from None
    pol = access_svc.policy(db, get_settings())
    session = access_svc.live_session(db, data.get("jti"), pol)
    if session is None or session.username != data["sub"]:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessão encerrada ou expirada")
    return replace(_principal_of(db, data, pol), session_id=session.id)


def _principal_of(db: Session, data: dict, pol) -> Principal:
    kind = data["kind"]
    if kind == "acct":
        # Permissões lidas do banco a cada requisição: revogar ou desativar vale na hora
        acct = db.scalar(select(PanelAccount).where(PanelAccount.username == data["sub"]))
        if acct is None or not acct.active or access_svc.is_expired(acct):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Acesso desativado ou vencido")
        principal = principal_from_account(acct)
        return replace(principal, pending=access_svc.pending_step(pol, acct, principal.permissions))
    if kind == "self":
        from app.models import User  # import local: evita ciclo models <-> security

        user = db.scalar(select(User).where(User.username == data["sub"]))
        if user is None or not user.active:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Usuário desativado")
        return principal_self(data["sub"], data.get("name", data["sub"]))
    if kind == "group":
        return principal_from_group(data["sub"], data.get("name", data["sub"]), data.get("role", "consulta"))
    return Principal(username=data["sub"], display_name=data.get("name", data["sub"]), role="admin")


PENDING_TEXT = {"senha": "Troque a sua senha para continuar", "2fa": "Ative a verificação em duas etapas para continuar"}


def any_principal(principal: Principal = Depends(session_principal)) -> Principal:
    """Qualquer sessão liberada, inclusive o usuário comum do portal."""
    if principal.pending:
        raise HTTPException(status.HTTP_403_FORBIDDEN, {"code": "pendente", "message": PENDING_TEXT[principal.pending]})
    return principal


def current_principal(principal: Principal = Depends(any_principal)) -> Principal:
    """Sessão da equipe do painel; o usuário comum do portal só acessa as rotas /me."""
    if principal.kind == "self":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Área restrita à equipe do painel")
    return principal


def require(*perms: str):
    """Dependência: exige todas as permissões informadas."""
    def check(principal: Principal = Depends(current_principal)) -> Principal:
        missing = [p for p in perms if not principal.can(p)]
        if missing:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Sem permissão: " + ", ".join(PERMISSIONS[p] for p in missing))
        return principal
    return check


require_admin = require("gerir_acessos")


def audit(db: Session, actor: Principal | str, action: str, detail: str | None = None) -> None:
    name = actor.username if isinstance(actor, Principal) else actor
    db.add(AuditLog(actor=name, action=action, detail=(detail or "")[:1024]))
