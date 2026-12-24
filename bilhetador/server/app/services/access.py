"""Segurança das contas do painel: política de senha, sessões e verificação em duas etapas (TOTP, RFC 6238)."""
import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from datetime import UTC, datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AccessPolicy, PanelAccount, PanelSession

ISSUER = "Bilhetador"
ONLINE_MINUTES = 5
_TOUCH_SECONDS = 60          # grava "visto por último" no máximo uma vez por minuto
_KEEP_CLOSED_DAYS = 90
_TOTP_STEP = 30
_RECOVERY_CODES = 8


def aware(dt: datetime | None) -> datetime | None:
    """O SQLite devolve datas sem fuso; no banco elas estão sempre em UTC."""
    return dt.replace(tzinfo=UTC) if dt is not None and dt.tzinfo is None else dt


# ---------- política ----------
def policy(db: Session, settings: Settings) -> AccessPolicy:
    """Política em vigor. Sem registro no banco valem os padrões (e a duração de sessão do .env)."""
    row = db.get(AccessPolicy, 1)
    if row is not None:
        return row
    return AccessPolicy(id=1, password_min_length=10, password_mixed=False, password_max_days=0, lockout_attempts=8,
                        lockout_minutes=15, session_minutes=settings.jwt_ttl_minutes, idle_minutes=0, require_2fa="none")


def password_problem(pol: AccessPolicy, password: str, username: str = "") -> str | None:
    if len(password) < pol.password_min_length:
        return f"A senha precisa ter pelo menos {pol.password_min_length} caracteres"
    if username and len(username) >= 3 and username.lower() in password.lower():
        return "A senha não pode conter o login"
    if pol.password_mixed and not (any(c.islower() for c in password) and any(c.isupper() for c in password)
                                   and any(c.isdigit() for c in password) and any(not c.isalnum() for c in password)):
        return "A senha precisa de letra maiúscula, letra minúscula, número e símbolo"
    return None


def needs_2fa(pol: AccessPolicy, permissions: frozenset[str]) -> bool:
    return pol.require_2fa == "all" or (pol.require_2fa == "admins" and "gerir_acessos" in permissions)


def pending_step(pol: AccessPolicy, acct: PanelAccount, permissions: frozenset[str]) -> str | None:
    """O que a pessoa precisa resolver antes de usar o painel: trocar a senha ou ativar as duas etapas."""
    if acct.auth == "local":
        if acct.must_change_password:
            return "senha"
        since = aware(acct.password_changed_at or acct.created_at)
        if pol.password_max_days and since and datetime.now(UTC) - since > timedelta(days=pol.password_max_days):
            return "senha"
    if needs_2fa(pol, permissions) and not acct.totp_enabled:
        return "2fa"
    return None


def is_expired(acct: PanelAccount) -> bool:
    return acct.expires_at is not None and aware(acct.expires_at) <= datetime.now(UTC)


def is_locked(acct: PanelAccount) -> bool:
    return acct.locked_until is not None and aware(acct.locked_until) > datetime.now(UTC)


def register_failure(pol: AccessPolicy, acct: PanelAccount) -> bool:
    """Conta a tentativa errada; True quando ela acabou de bloquear a conta."""
    acct.failed_attempts = (acct.failed_attempts or 0) + 1
    if pol.lockout_attempts and acct.failed_attempts >= pol.lockout_attempts:
        acct.locked_until = datetime.now(UTC) + timedelta(minutes=pol.lockout_minutes)
        acct.failed_attempts = 0
        return True
    return False


# ---------- sessões ----------
def open_session(db: Session, username: str, kind: str, minutes: int, ip: str | None, agent: str | None) -> PanelSession:
    now = datetime.now(UTC)
    db.execute(delete(PanelSession).where(PanelSession.expires_at < now - timedelta(days=_KEEP_CLOSED_DAYS)))
    row = PanelSession(token_id=secrets.token_urlsafe(24), username=username, kind=kind, ip=(ip or "")[:64] or None,
                       user_agent=(agent or "")[:255] or None, created_at=now, last_seen_at=now,
                       expires_at=now + timedelta(minutes=minutes))
    db.add(row)
    return row


def live_session(db: Session, token_id: str | None, pol: AccessPolicy) -> PanelSession | None:
    """Sessão aberta e dentro do prazo, ou None. Atualiza "visto por último"."""
    if not token_id:
        return None
    row = db.scalar(select(PanelSession).where(PanelSession.token_id == token_id))
    now = datetime.now(UTC)
    if row is None or row.revoked_at is not None or aware(row.expires_at) <= now:
        return None
    seen = aware(row.last_seen_at)
    if pol.idle_minutes and now - seen > timedelta(minutes=pol.idle_minutes):
        return None
    if (now - seen).total_seconds() >= _TOUCH_SECONDS:
        row.last_seen_at = now
        db.commit()
    return row


def open_sessions(db: Session, pol: AccessPolicy, username: str | None = None) -> list[PanelSession]:
    now = datetime.now(UTC)
    stmt = select(PanelSession).where(PanelSession.revoked_at.is_(None), PanelSession.expires_at > now)
    if pol.idle_minutes:
        stmt = stmt.where(PanelSession.last_seen_at > now - timedelta(minutes=pol.idle_minutes))
    if username:
        stmt = stmt.where(PanelSession.username == username)
    return list(db.scalars(stmt.order_by(PanelSession.last_seen_at.desc())))


def close_sessions(db: Session, username: str, actor: str, kinds: tuple[str, ...] = ("acct",),
                   keep: int | None = None) -> int:
    """Encerra as sessões abertas do login. `kinds` separa a conta do painel do administrador do .env de mesmo nome."""
    stmt = (update(PanelSession).where(PanelSession.username == username, PanelSession.kind.in_(kinds),
                                       PanelSession.revoked_at.is_(None), PanelSession.expires_at > datetime.now(UTC))
            .values(revoked_at=datetime.now(UTC), revoked_by=actor))
    if keep:
        stmt = stmt.where(PanelSession.id != keep)
    return db.execute(stmt.execution_options(synchronize_session="fetch")).rowcount


# ---------- verificação em duas etapas ----------
def _fernet(settings: Settings) -> Fernet:
    digest = hashlib.sha256(b"bilhetador-2fa:" + settings.secret_key.get_secret_value().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def seal(settings: Settings, secret: str) -> str:
    return _fernet(settings).encrypt(secret.encode()).decode()


def unseal(settings: Settings, token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet(settings).decrypt(token.encode()).decode()
    except InvalidToken:  # a SECRET_KEY mudou: um administrador precisa redefinir as duas etapas
        return None


def totp_uri(username: str, secret: str) -> str:
    return f"otpauth://totp/{ISSUER}:{username}?secret={secret}&issuer={ISSUER}&digits=6&period={_TOTP_STEP}"


def totp_at(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def matching_step(secret: str, code: str, last_step: int | None = None) -> int | None:
    """Passo de 30 s do código (aceita 1 passo de atraso ou adianto). Um código usado não vale de novo."""
    current = int(time.time()) // _TOTP_STEP
    for step in (current, current - 1, current + 1):
        if hmac.compare_digest(totp_at(secret, step), code) and (last_step is None or step > last_step):
            return step
    return None


def _hash_recovery(code: str) -> str:
    # Código aleatório de 50 bits, de uso único e atrás do bloqueio por tentativas: SHA-256 é suficiente.
    return hashlib.sha256(code.replace("-", "").upper().encode()).hexdigest()


def new_recovery_codes(acct: PanelAccount) -> list[str]:
    raw = [base64.b32encode(secrets.token_bytes(7)).decode()[:10] for _ in range(_RECOVERY_CODES)]
    acct.recovery_codes = json.dumps([_hash_recovery(c) for c in raw])
    return [f"{c[:5]}-{c[5:]}" for c in raw]


def recovery_left(acct: PanelAccount) -> int:
    return len(json.loads(acct.recovery_codes or "[]"))


def check_second_factor(settings: Settings, acct: PanelAccount, code: str) -> bool:
    """Confere o código do aplicativo ou gasta um código de recuperação."""
    code = code.strip().replace(" ", "")
    if len(code) == 6 and code.isascii() and code.isdigit():
        secret = unseal(settings, acct.totp_secret_enc)
        step = matching_step(secret, code, acct.totp_last_step) if secret else None
        if step is None:
            return False
        acct.totp_last_step = step
        return True
    left, wanted = json.loads(acct.recovery_codes or "[]"), _hash_recovery(code)
    if wanted not in left:
        return False
    left.remove(wanted)
    acct.recovery_codes = json.dumps(left)
    return True


def clear_second_factor(acct: PanelAccount) -> None:
    acct.totp_enabled = False
    acct.totp_secret_enc = acct.recovery_codes = acct.totp_last_step = None
