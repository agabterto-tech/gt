"""Login (AD ou administrador local de contingência) e sessão."""
import time
from collections import defaultdict, deque
from dataclasses import replace
from datetime import UTC, datetime

import segno
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import PanelAccount, PanelSession, User
from app.schemas import CodeIn, LoginRequest, Me, OwnPasswordIn
from app.security import (SESSION_COOKIE, Principal, audit, hash_password, issue_token, principal_from_account, principal_self,
                          role_label, session_principal, verify_password)
from app.services import access as svc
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


class _SecondFactorNeeded(Exception):
    """Senha certa, falta o código das duas etapas."""


def _local_admin(username: str, password: str) -> Principal | None:
    settings = get_settings()
    if settings.admin_password_hash is None or username.lower() != settings.admin_username.lower():
        return None
    if verify_password(password, settings.admin_password_hash.get_secret_value()):
        return Principal(settings.admin_username, "Administrador local", "admin")
    return None


def _group_login(db: Session, username: str, password: str) -> Principal | None:
    """Sem conta cadastrada vale o grupo do AD; sem grupo, o portal do colaborador."""
    settings = get_settings()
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


def _account_login(db: Session, acct: PanelAccount, body: LoginRequest) -> Principal | None:
    settings = get_settings()
    if not acct.active or svc.is_expired(acct) or svc.is_locked(acct):
        return None
    local = acct.auth == "local"
    if local:
        ok = bool(acct.password_hash) and verify_password(body.password, acct.password_hash)
    else:
        ok = ad.verify_credentials(settings, body.username, body.password) is not None
    if ok and acct.totp_enabled:
        if not body.code:
            raise _SecondFactorNeeded
        ok = svc.check_second_factor(settings, acct, body.code)
        local = True  # a senha já conferiu: código errado sempre conta para o bloqueio
    if not ok:
        # Senha do AD errada não conta aqui: o próprio domínio bloqueia, e uma queda do AD não pode travar contas
        if local and svc.register_failure(svc.policy(db, settings), acct):
            audit(db, acct.username, "acesso_bloqueado", f"{acct.username}: excesso de tentativas")
        return None
    acct.failed_attempts, acct.locked_until, acct.last_login_at = 0, None, datetime.now(UTC)
    return principal_from_account(acct)


def _me(db: Session, p: Principal) -> Me:
    label = "Colaborador" if p.kind == "self" else role_label(db, p.role)
    return Me(username=p.username, display_name=p.display_name, role=p.role, role_label=label, pending=p.pending,
              permissions=sorted(p.permissions), departments=list(p.departments))


@router.post("/login", response_model=Me)
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> Me:
    client = request.client.host if request.client else "?"
    key = f"{client}|{body.username.lower()}"
    _throttle(key)
    principal = _local_admin(body.username, body.password)
    acct = None
    if principal is None:
        acct = db.scalar(select(PanelAccount).where(PanelAccount.username == normalize_username(body.username)))
        try:
            principal = _account_login(db, acct, body) if acct else _group_login(db, body.username, body.password)
        except _SecondFactorNeeded:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, {
                "code": "2fa", "message": "Informe o código do aplicativo autenticador"}) from None
    if principal is None:
        audit(db, body.username[:128], "login_falhou", f"ip={client}")
        db.commit()
        # Mesma mensagem para todos os motivos: não revela se a conta existe, venceu ou está bloqueada
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            "Não foi possível entrar. Confira os dados; o acesso também pode estar bloqueado, vencido ou sem permissão.")
    _attempts.pop(key, None)
    pol = svc.policy(db, get_settings())
    session = svc.open_session(db, principal.username, principal.kind, pol.session_minutes, client,
                               request.headers.get("user-agent"))
    audit(db, principal, "login", f"ip={client} perfil={principal.role}")
    db.commit()
    response.set_cookie(
        SESSION_COOKIE, issue_token(principal, session), httponly=True, samesite="strict",
        secure=get_settings().cookie_secure, max_age=pol.session_minutes * 60, path="/",
    )
    if acct is not None:
        principal = replace(principal, pending=svc.pending_step(pol, acct, principal.permissions))
    return _me(db, principal)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    try:
        principal = session_principal(request, db)
    except HTTPException:
        return  # sessão já encerrada: basta apagar o cookie
    session = db.get(PanelSession, principal.session_id)
    session.revoked_at, session.revoked_by = datetime.now(UTC), principal.username
    audit(db, principal, "logout")
    db.commit()


@router.get("/me", response_model=Me)
def me(db: Session = Depends(get_db), principal: Principal = Depends(session_principal)) -> Me:
    return _me(db, principal)


# ---------- minha conta ----------
def _own_account(db: Session, who: Principal) -> PanelAccount:
    acct = db.scalar(select(PanelAccount).where(PanelAccount.username == who.username)) if who.kind == "acct" else None
    if acct is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Disponível só para contas cadastradas em Administração de usuários")
    return acct


def session_out(row: PanelSession, current_id: int | None) -> dict:
    return {"id": row.id, "username": row.username, "kind": row.kind, "ip": row.ip, "user_agent": row.user_agent,
            "created_at": svc.aware(row.created_at), "last_seen_at": svc.aware(row.last_seen_at),
            "expires_at": svc.aware(row.expires_at), "current": row.id == current_id}


@router.get("/profile")
def profile(db: Session = Depends(get_db), who: Principal = Depends(session_principal)) -> dict:
    pol = svc.policy(db, get_settings())
    sessions = [session_out(s, who.session_id) for s in svc.open_sessions(db, pol, who.username) if s.kind == who.kind]
    out = {**_me(db, who).model_dump(), "kind": who.kind, "sessions": sessions, "account": None,
           "policy": {"password_min_length": pol.password_min_length, "password_mixed": pol.password_mixed}}
    if who.kind == "acct":
        a = _own_account(db, who)
        out["account"] = {"email": a.email, "job_title": a.job_title, "auth": a.auth, "totp_enabled": a.totp_enabled,
                          "totp_required": svc.needs_2fa(pol, who.permissions), "recovery_left": svc.recovery_left(a),
                          "password_changed_at": svc.aware(a.password_changed_at), "expires_at": svc.aware(a.expires_at),
                          "last_login_at": svc.aware(a.last_login_at)}
    return out


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
def change_own_password(body: OwnPasswordIn, db: Session = Depends(get_db), who: Principal = Depends(session_principal)) -> None:
    acct = _own_account(db, who)
    if acct.auth != "local":
        raise HTTPException(status.HTTP_409_CONFLICT, "Sua senha é a da rede: troque pelo Windows")
    _throttle(f"senha|{acct.username}")
    if not acct.password_hash or not verify_password(body.current, acct.password_hash):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "A senha atual não confere")
    problem = svc.password_problem(svc.policy(db, get_settings()), body.password, acct.username)
    if problem is None and body.password == body.current:
        problem = "Escolha uma senha diferente da atual"
    if problem:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, problem)
    acct.password_hash, acct.password_changed_at, acct.must_change_password = hash_password(body.password), datetime.now(UTC), False
    svc.close_sessions(db, acct.username, who.username, keep=who.session_id)
    audit(db, who, "senha_propria_alterada")
    db.commit()


@router.post("/2fa/setup")
def setup_2fa(db: Session = Depends(get_db), who: Principal = Depends(session_principal)) -> dict:
    acct = _own_account(db, who)
    if acct.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "A verificação em duas etapas já está ativa")
    secret = svc.new_totp_secret()
    acct.totp_secret_enc = svc.seal(get_settings(), secret)
    db.commit()
    qr = segno.make(svc.totp_uri(acct.username, secret), error="m").svg_data_uri(scale=6, border=2, dark="#04302b", light="#fff")
    return {"secret": secret, "qr": qr}


@router.post("/2fa/enable")
def enable_2fa(body: CodeIn, db: Session = Depends(get_db), who: Principal = Depends(session_principal)) -> dict:
    acct = _own_account(db, who)
    secret = svc.unseal(get_settings(), acct.totp_secret_enc)
    if acct.totp_enabled or not secret:
        raise HTTPException(status.HTTP_409_CONFLICT, "Comece de novo a ativação das duas etapas")
    _throttle(f"2fa|{acct.username}")
    step = svc.matching_step(secret, body.code.strip().replace(" ", ""))
    if step is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Código incorreto. Confira a hora do celular e tente de novo")
    acct.totp_enabled, acct.totp_last_step = True, step
    codes = svc.new_recovery_codes(acct)
    svc.close_sessions(db, acct.username, who.username, keep=who.session_id)
    audit(db, who, "2fa_ativado")
    db.commit()
    return {"recovery_codes": codes}


def _checked_factor(db: Session, who: Principal, code: str) -> PanelAccount:
    acct = _own_account(db, who)
    if not acct.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, "A verificação em duas etapas não está ativa")
    _throttle(f"2fa|{acct.username}")
    if not svc.check_second_factor(get_settings(), acct, code):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Código incorreto ou já usado. Espere o próximo código")
    return acct


@router.post("/2fa/recovery")
def renew_recovery(body: CodeIn, db: Session = Depends(get_db), who: Principal = Depends(session_principal)) -> dict:
    codes = svc.new_recovery_codes(_checked_factor(db, who, body.code))
    audit(db, who, "2fa_codigos_gerados")
    db.commit()
    return {"recovery_codes": codes}


@router.post("/2fa/disable", status_code=status.HTTP_204_NO_CONTENT)
def disable_2fa(body: CodeIn, db: Session = Depends(get_db), who: Principal = Depends(session_principal)) -> None:
    if svc.needs_2fa(svc.policy(db, get_settings()), who.permissions):
        raise HTTPException(status.HTTP_409_CONFLICT, "A política de segurança exige as duas etapas para o seu perfil")
    svc.clear_second_factor(_checked_factor(db, who, body.code))
    audit(db, who, "2fa_desativado")
    db.commit()


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def close_own_session(session_id: int, db: Session = Depends(get_db), who: Principal = Depends(session_principal)) -> None:
    row = db.get(PanelSession, session_id)
    if row is None or row.username != who.username or row.kind != who.kind or row.revoked_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Sessão não encontrada")
    row.revoked_at, row.revoked_by = datetime.now(UTC), who.username
    audit(db, who, "sessao_encerrada", f"{row.username} ip={row.ip}")
    db.commit()


@router.post("/sessions/close-others")
def close_other_sessions(db: Session = Depends(get_db), who: Principal = Depends(session_principal)) -> dict:
    closed = svc.close_sessions(db, who.username, who.username, kinds=(who.kind,), keep=who.session_id)
    audit(db, who, "sessao_encerrada", f"{who.username}: {closed} outras sessões")
    db.commit()
    return {"closed": closed}
