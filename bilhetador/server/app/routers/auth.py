"""Login (AD ou administrador local de contingência) e sessão."""
import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.schemas import LoginRequest, Me
from app.security import SESSION_COOKIE, Principal, audit, current_principal, issue_token, verify_password
from app.services import ad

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


@router.post("/login", response_model=Me)
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> Me:
    client = request.client.host if request.client else "?"
    _throttle(f"{client}|{body.username.lower()}")
    principal = _local_admin(body.username, body.password) or ad.authenticate(
        get_settings(), body.username, body.password
    )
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
    return Me(username=principal.username, display_name=principal.display_name, role=principal.role)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/me", response_model=Me)
def me(principal: Principal = Depends(current_principal)) -> Me:
    return Me(username=principal.username, display_name=principal.display_name, role=principal.role)
