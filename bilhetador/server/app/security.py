"""Hash de senhas/chaves, sessão JWT e dependências de autorização."""
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import AuditLog, PrintServer

SESSION_COOKIE = "bilhetador_session"
JWT_ALG = "HS256"
Role = Literal["admin", "viewer"]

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
    role: Role


def issue_token(principal: Principal) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": principal.username,
        "name": principal.display_name,
        "role": principal.role,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_ttl_minutes),
    }
    return jwt.encode(payload, settings.secret_key.get_secret_value(), algorithm=JWT_ALG)


def current_principal(request: Request) -> Principal:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Não autenticado")
    try:
        data = jwt.decode(token, get_settings().secret_key.get_secret_value(), algorithms=[JWT_ALG])
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessão inválida ou expirada") from None
    return Principal(username=data["sub"], display_name=data.get("name", data["sub"]), role=data["role"])


def require_admin(principal: Principal = Depends(current_principal)) -> Principal:
    if principal.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Requer perfil administrador")
    return principal


def audit(db: Session, actor: Principal | str, action: str, detail: str | None = None) -> None:
    name = actor.username if isinstance(actor, Principal) else actor
    db.add(AuditLog(actor=name, action=action, detail=(detail or "")[:1024]))
