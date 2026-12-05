"""Login (AD ou administrador local de contingência) e sessão."""
import time
from collections import defaultdict, deque

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import PanelAccount, User
from app.schemas import LoginRequest, Me
from app.security import (SESSION_COOKIE, Principal, audit, any_principal, issue_token, principal_from_account, principal_self,
                          verify_password)
from app.services import ad
from app.services.ingest import normalize_username

router = APIRouter(prefix="/api/v1/auth", tags=["autenticação"])

_WINDOW_S, _MAX_ATTEMPTS = 300, 10
_attempts: dict[str, deque[float]] = defaultdict(deque)


def _throttle(key: str) -> None:
    now = time.monotonic()
    bucket = _attempts[key]
    while bucket and now - bucket[0] > _WINDOW_S:
        bucket.popleft()
    if len(bucket) >= _MAX_ATTEMPTS:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Muitas tentativas. Aguarde alguns minutos.")
    bucket.append(now)


def _local_admin(username: str, password: str) -> Principal | None:
    settings = get_settings()
    if settings.admin_password_hash is None or username.lower() != settings.admin_username.lower():
        return None
    if verify_password(password, settings.admin_password_hash.get_secret_value()):
        return Principal(settings.admin_username, "Administrador local", "admin")
    return None


def _account_login(db: Session, username: str, password: str) -> Principal | None:
    """Conta cadastrada em Acessos tem prioridade; sem conta, vale o grupo do AD."""
    settings = get_settings()
    acct = db.scalar(select(PanelAccount).where(PanelAccount.username == normalize_username(username)))
    if acct is None:
        found = ad.verify_credentials(settings, username, password)
        if found is None:
            return None
        sam, display, groups = found
        principal = ad.principal_for_groups(settings, sam, display, groups)
        if principal is None and settings.portal_enabled:
            user = db.scalar(select(User).where(User.username == sam))
            if user is not None and user.active:
                principal = principal_self(sam, user.display_name or display)
        return principal
    if not acct.active:
        return None
    if acct.auth == "local":
        ok = bool(acct.password_hash) and verify_password(password, acct.password_hash)
    else:
        ok = ad.verify_credentials(settings, username, password) is not None
    if not ok:
        return None
    acct.last_login_at = datetime.now(UTC)
    return principal_from_account(acct)


def _me(p: Principal) -> Me:
    return Me(username=p.username, display_name=p.display_name, role=p.role,
              permissions=sorted(p.permissions), departments=list(p.departments))


@router.post("/login", response_model=Me)
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> Me:
    client = request.client.host if request.client else "?"
    _throttle(f"{client}|{body.username.lower()}")
    principal = _local_admin(body.username, body.password) or _account_login(db, body.username, body.password)
    if principal is None:
        audit(db, body.username[:128], "login_falhou", f"ip={client}")
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Usuário ou senha inválidos, ou sem permissão de acesso")
    audit(db, principal, "login", f"ip={client} perfil={principal.role}")
    db.commit()
    response.set_cookie(
        SESSION_COOKIE, issue_token(principal), httponly=True, samesite="strict",
        secure=get_settings().cookie_secure, max_age=get_settings().jwt_ttl_minutes * 60, path="/",
    )
    return _me(principal)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/me", response_model=Me)
def me(principal: Principal = Depends(any_principal)) -> Me:
    return _me(principal)
