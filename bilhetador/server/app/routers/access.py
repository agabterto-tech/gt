"""Administração de usuários do painel: contas, perfis, sessões, política de segurança e atividade."""
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import AccessPolicy, AuditLog, CustomRole, Department, PanelAccount, PanelSession
from app.routers.admin import AUDIT_LABELS
from app.routers.auth import session_out
from app.schemas import AccountBulkIn, AccountIn, AccountUpdate, PasswordIn, PolicyIn, RoleIn
from app.security import (PERMISSION_GROUPS, PERMISSIONS, ROLE_PRESETS, Principal, account_departments, account_permissions,
                          audit, hash_password, require)
from app.services import access as svc
from app.services.exporter import Col, export
from app.services.ingest import normalize_username

router = APIRouter(prefix="/api/v1/access", tags=["acessos"])
manage = require("gerir_acessos")
STALE_DAYS = 90


def _role_names(db: Session) -> dict[str, str]:
    return {**{k: label for k, (label, _) in ROLE_PRESETS.items()},
            **{f"r{r.id}": r.name for r in db.scalars(select(CustomRole))}}


def _state(a: PanelAccount) -> str:
    if not a.active:
        return "desativado"
    if svc.is_expired(a):
        return "vencido"
    return "bloqueado" if svc.is_locked(a) else "ativo"


def _out(a: PanelAccount, names: dict[str, str], online: frozenset[str] = frozenset()) -> dict:
    return {"id": a.id, "username": a.username, "display_name": a.display_name, "email": a.email, "auth": a.auth,
            "role": a.role, "role_label": names.get(a.role, a.role), "permissions": sorted(account_permissions(a)),
            "department_ids": list(account_departments(a)), "active": a.active, "state": _state(a),
            "has_password": bool(a.password_hash), "must_change_password": a.must_change_password,
            "job_title": a.job_title, "notes": a.notes, "totp_enabled": a.totp_enabled, "online": a.username in online,
            "created_at": svc.aware(a.created_at), "last_login_at": svc.aware(a.last_login_at),
            "expires_at": svc.aware(a.expires_at), "locked_until": svc.aware(a.locked_until),
            "password_changed_at": svc.aware(a.password_changed_at)}


def _get(db: Session, acct_id: int) -> PanelAccount:
    a = db.get(PanelAccount, acct_id)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Acesso não encontrado")
    return a


def _clean_perms(perms: list[str]) -> str:
    bad = [p for p in perms if p not in PERMISSIONS]
    if bad:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Permissão desconhecida: {', '.join(bad)}")
    return ",".join(sorted(set(perms)))


def _clean_depts(db: Session, ids: list[int]) -> str:
    ids = sorted(set(ids))
    if ids and len(db.scalars(select(Department.id).where(Department.id.in_(ids))).all()) != len(ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Setor inexistente no escopo")
    return ",".join(map(str, ids))


def _custom_role(db: Session, key: str) -> CustomRole:
    row = db.get(CustomRole, int(key[1:]))
    if row is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Perfil inexistente")
    return row


def _apply_role(db: Session, a: PanelAccount, role: str, permissions: list[str] | None = None) -> None:
    """Perfil criado no painel copia as permissões para a conta; nos prontos, elas vêm do código."""
    a.role = role
    if role not in ROLE_PRESETS:
        a.permissions = _custom_role(db, role).permissions
    elif role == "personalizado":
        if permissions is not None:
            a.permissions = _clean_perms(permissions)
    else:
        a.permissions = ""


# ---------- quem pode mexer em quem ----------
def _within_reach(admin: Principal, perms: frozenset[str], depts: tuple[int, ...]) -> bool:
    in_scope = not admin.departments or (bool(depts) and set(depts) <= set(admin.departments))
    return perms <= admin.permissions and in_scope


def _guard(admin: Principal, a: PanelAccount) -> None:
    """Ninguém altera, nem cria, uma conta com mais poder do que a própria."""
    if not _within_reach(admin, account_permissions(a), account_departments(a)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Esse acesso tem permissões ou setores além dos seus")


def _guard_full(admin: Principal) -> None:
    if admin.permissions != frozenset(PERMISSIONS) or admin.departments:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Só um administrador completo pode alterar isso")


def _guard_self(admin: Principal, a: PanelAccount, new_deadline: bool = False) -> None:
    if admin.kind == "acct" and a.username == admin.username and (
            not a.active or new_deadline or "gerir_acessos" not in account_permissions(a)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Você não pode desativar, limitar o prazo nem rebaixar o seu próprio acesso")


def _guard_last_admin(db: Session) -> None:
    """Sem administrador no .env, precisa sobrar uma conta ativa e sem prazo que administre os acessos."""
    if get_settings().admin_password_hash is not None:
        return
    db.flush()
    rows = db.scalars(select(PanelAccount).where(PanelAccount.active.is_(True), PanelAccount.expires_at.is_(None)))
    if not any("gerir_acessos" in account_permissions(a) for a in rows):
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Mantenha ao menos um administrador ativo")


def _set_password(db: Session, a: PanelAccount, password: str, must_change: bool) -> None:
    problem = svc.password_problem(svc.policy(db, get_settings()), password, a.username)
    if problem:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, problem)
    a.password_hash, a.password_changed_at, a.must_change_password = hash_password(password), datetime.now(UTC), must_change
    a.auth, a.failed_attempts, a.locked_until = "local", 0, None


# ---------- visão geral e listas ----------
@router.get("/meta")
def meta(db: Session = Depends(get_db), _: Principal = Depends(manage)) -> dict:
    used = dict(db.execute(select(PanelAccount.role, func.count()).group_by(PanelAccount.role)).all())
    roles = [{"key": k, "label": label, "permissions": sorted(perms), "builtin": True, "description": None, "accounts": used.get(k, 0)}
             for k, (label, perms) in ROLE_PRESETS.items()]
    roles += [{"key": f"r{r.id}", "id": r.id, "label": r.name, "permissions": [p for p in r.permissions.split(",") if p],
               "builtin": False, "description": r.description, "accounts": used.get(f"r{r.id}", 0)}
              for r in db.scalars(select(CustomRole).order_by(CustomRole.name))]
    return {"permissions": [{"key": k, "label": v} for k, v in PERMISSIONS.items()],
            "groups": [{"label": label, "permissions": list(keys)} for label, keys in PERMISSION_GROUPS], "roles": roles}


def _online(db: Session) -> list[PanelSession]:
    since = datetime.now(UTC) - timedelta(minutes=svc.ONLINE_MINUTES)
    return [s for s in svc.open_sessions(db, svc.policy(db, get_settings())) if svc.aware(s.last_seen_at) >= since]


@router.get("/overview")
def overview(db: Session = Depends(get_db), _: Principal = Depends(manage)) -> dict:
    now = datetime.now(UTC)
    accounts = [a for a in db.scalars(select(PanelAccount)) if _state(a) in ("ativo", "bloqueado")]
    stale = now - timedelta(days=STALE_DAYS)
    return {
        "active": len(accounts),
        "admins": sum("gerir_acessos" in account_permissions(a) for a in accounts),
        "with_2fa": sum(a.totp_enabled for a in accounts),
        "locked": sum(svc.is_locked(a) for a in accounts),
        "stale": sum(svc.aware(a.last_login_at or a.created_at) < stale for a in accounts),
        "expiring": sum(a.expires_at is not None and svc.aware(a.expires_at) < now + timedelta(days=7) for a in accounts),
        "online": len({(s.username, s.kind) for s in _online(db)}),
        "failed_24h": db.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.action == "login_falhou", AuditLog.at >= now - timedelta(hours=24))) or 0,
        "stale_days": STALE_DAYS,
    }


@router.get("/accounts")
def list_accounts(db: Session = Depends(get_db), _: Principal = Depends(manage)) -> list[dict]:
    names, online = _role_names(db), frozenset(s.username for s in _online(db) if s.kind == "acct")
    return [_out(a, names, online) for a in db.scalars(select(PanelAccount).order_by(PanelAccount.username))]


# ---------- contas ----------
@router.post("/accounts", status_code=201)
def create_account(body: AccountIn, db: Session = Depends(get_db), admin: Principal = Depends(manage)) -> dict:
    if body.auth == "local" and not body.password:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Conta local precisa de senha")
    a = PanelAccount(username=normalize_username(body.username), display_name=body.display_name, email=body.email, auth=body.auth,
                     job_title=body.job_title, notes=body.notes, expires_at=body.expires_at, active=body.active, permissions="",
                     department_ids=_clean_depts(db, body.department_ids), created_at=datetime.now(UTC))
    _apply_role(db, a, body.role, body.permissions)
    _guard(admin, a)
    if body.auth == "local":
        _set_password(db, a, body.password, body.must_change_password)
    db.add(a)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um acesso para esse login") from None
    # Quem estava logado pelo grupo do AD ou no portal entra de novo, já com as permissões da conta
    svc.close_sessions(db, a.username, admin.username, kinds=("group", "self"))
    audit(db, admin, "acesso_criado", f"{a.username} perfil={a.role} auth={a.auth}")
    db.commit()
    return _out(a, _role_names(db))


@router.patch("/accounts/{acct_id}")
def update_account(acct_id: int, body: AccountUpdate, db: Session = Depends(get_db),
                   admin: Principal = Depends(manage)) -> dict:
    a = _get(db, acct_id)
    _guard(admin, a)
    changes = body.model_dump(exclude_unset=True)
    for field in ("display_name", "email", "job_title", "notes"):
        if field in changes:
            setattr(a, field, (changes[field] or "").strip() or None)
    deadline = svc.aware(a.expires_at)
    if "expires_at" in changes:
        a.expires_at = changes["expires_at"]
    if changes.get("auth"):
        a.auth = changes["auth"]
        if a.auth == "ad":
            a.password_hash, a.password_changed_at, a.must_change_password = None, None, False
    if changes.get("role") or changes.get("permissions") is not None:
        _apply_role(db, a, changes.get("role") or a.role, changes.get("permissions"))
    if changes.get("department_ids") is not None:
        a.department_ids = _clean_depts(db, changes["department_ids"])
    if changes.get("active") is not None:
        a.active = changes["active"]
    if changes.get("must_change_password") is not None:
        a.must_change_password = changes["must_change_password"] and a.auth == "local"
    if a.auth == "local" and not a.password_hash:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Defina uma senha antes de usar login local")
    _guard(admin, a)
    _guard_self(admin, a, new_deadline=svc.aware(a.expires_at) != deadline)
    _guard_last_admin(db)
    if not a.active:
        svc.close_sessions(db, a.username, admin.username)
    audit(db, admin, "acesso_alterado", f"{a.username}: {body.model_dump(mode='json', exclude_unset=True)}")
    db.commit()
    return _out(a, _role_names(db))


@router.post("/accounts/bulk")
def bulk_accounts(body: AccountBulkIn, db: Session = Depends(get_db), admin: Principal = Depends(manage)) -> dict:
    if body.action == "set_role" and body.role in (None, "personalizado"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Escolha um perfil pronto ou criado no painel")
    accounts = db.scalars(select(PanelAccount).where(PanelAccount.id.in_(body.ids))).all()
    if not accounts:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nenhum acesso encontrado")
    affected = 0
    for a in accounts:
        _guard(admin, a)
        if body.action in ("activate", "deactivate"):
            a.active = body.action == "activate"
        elif body.action == "set_role":
            _apply_role(db, a, body.role)
            _guard(admin, a)
        elif body.action == "require_password":
            if a.auth != "local":
                continue  # a senha do AD não é trocada por aqui
            a.must_change_password = True
        _guard_self(admin, a)
        if body.action in ("deactivate", "close_sessions"):
            svc.close_sessions(db, a.username, admin.username, keep=admin.session_id)
        affected += 1
    _guard_last_admin(db)
    audit(db, admin, "acesso_em_lote", f"{body.action}{f'={body.role}' if body.role else ''}: "
                                       f"{', '.join(a.username for a in accounts)}")
    db.commit()
    return {"affected": affected}


@router.post("/accounts/{acct_id}/password", status_code=204)
def set_password(acct_id: int, body: PasswordIn, db: Session = Depends(get_db), admin: Principal = Depends(manage)):
    a = _get(db, acct_id)
    _guard(admin, a)
    _set_password(db, a, body.password, body.must_change_password)
    svc.close_sessions(db, a.username, admin.username, keep=admin.session_id)
    audit(db, admin, "acesso_senha_definida", a.username)
    db.commit()


@router.post("/accounts/{acct_id}/unlock", status_code=204)
def unlock_account(acct_id: int, db: Session = Depends(get_db), admin: Principal = Depends(manage)):
    a = _get(db, acct_id)
    _guard(admin, a)
    a.failed_attempts, a.locked_until = 0, None
    audit(db, admin, "acesso_desbloqueado", a.username)
    db.commit()


@router.post("/accounts/{acct_id}/reset-2fa", status_code=204)
def reset_second_factor(acct_id: int, db: Session = Depends(get_db), admin: Principal = Depends(manage)):
    """Para quem perdeu o celular: a pessoa volta a entrar só com a senha e ativa de novo."""
    a = _get(db, acct_id)
    _guard(admin, a)
    if admin.kind == "acct" and a.username == admin.username:
        raise HTTPException(status.HTTP_409_CONFLICT, "Desative as suas duas etapas em Minha conta, com o código do aplicativo")
    svc.clear_second_factor(a)
    svc.close_sessions(db, a.username, admin.username)
    audit(db, admin, "acesso_2fa_redefinido", a.username)
    db.commit()


@router.delete("/accounts/{acct_id}", status_code=204)
def delete_account(acct_id: int, db: Session = Depends(get_db), admin: Principal = Depends(manage)):
    a = _get(db, acct_id)
    if a.username == admin.username:
        raise HTTPException(status.HTTP_409_CONFLICT, "Você não pode excluir o seu próprio acesso")
    _guard(admin, a)
    svc.close_sessions(db, a.username, admin.username)
    audit(db, admin, "acesso_excluido", a.username)
    db.delete(a)
    _guard_last_admin(db)
    db.commit()


@router.get("/accounts/{acct_id}/activity")
def account_activity(acct_id: int, limit: int = Query(40, ge=1, le=200), db: Session = Depends(get_db),
                     admin: Principal = Depends(manage)) -> dict:
    """Sessões abertas e linha do tempo: o que a pessoa fez e o que fizeram na conta dela."""
    a = _get(db, acct_id)
    about = and_(AuditLog.action.like("acesso%"),
                 or_(AuditLog.detail == a.username, AuditLog.detail.startswith(f"{a.username} ", autoescape=True),
                     AuditLog.detail.startswith(f"{a.username}:", autoescape=True)))
    rows = db.scalars(select(AuditLog).where(or_(func.lower(AuditLog.actor) == a.username, about))
                      .order_by(AuditLog.at.desc(), AuditLog.id.desc()).limit(limit))
    sessions = [s for s in svc.open_sessions(db, svc.policy(db, get_settings()), a.username) if s.kind == "acct"]
    return {"sessions": [session_out(s, admin.session_id) for s in sessions],
            "events": [{"at": svc.aware(r.at), "actor": r.actor, "action": r.action,
                        "label": AUDIT_LABELS.get(r.action, r.action), "detail": r.detail} for r in rows]}


# ---------- perfis ----------
def _guard_role(admin: Principal, *perm_lists: str) -> None:
    perms = frozenset(p for text in perm_lists for p in text.split(",") if p)
    if admin.departments or not perms <= admin.permissions:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Esse perfil tem permissões ou alcance além dos seus")


def _role_name_free(db: Session, name: str, role_id: int | None = None) -> str:
    name = name.strip()
    taken = {label.lower() for label, _ in ROLE_PRESETS.values()}
    taken |= {r.name.lower() for r in db.scalars(select(CustomRole)) if r.id != role_id}
    if name.lower() in taken:
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um perfil com esse nome")
    return name


@router.post("/roles", status_code=201)
def create_role(body: RoleIn, db: Session = Depends(get_db), admin: Principal = Depends(manage)) -> dict:
    perms = _clean_perms(body.permissions)
    _guard_role(admin, perms)
    row = CustomRole(name=_role_name_free(db, body.name), description=body.description, permissions=perms)
    db.add(row)
    db.flush()
    audit(db, admin, "perfil_criado", f"{row.name}: {perms}")
    db.commit()
    return {"key": f"r{row.id}", "id": row.id}


@router.put("/roles/{role_id}")
def update_role(role_id: int, body: RoleIn, db: Session = Depends(get_db), admin: Principal = Depends(manage)) -> dict:
    row = _custom_role(db, f"r{role_id}")
    perms = _clean_perms(body.permissions)
    _guard_role(admin, row.permissions, perms)
    row.name, row.description, row.permissions = _role_name_free(db, body.name, role_id), body.description, perms
    accounts = db.scalars(select(PanelAccount).where(PanelAccount.role == f"r{role_id}")).all()
    for a in accounts:
        a.permissions = perms
        _guard_self(admin, a)
    _guard_last_admin(db)
    audit(db, admin, "perfil_alterado", f"{row.name} ({len(accounts)} contas): {perms}")
    db.commit()
    return {"key": f"r{row.id}", "id": row.id, "accounts": len(accounts)}


@router.delete("/roles/{role_id}", status_code=204)
def delete_role(role_id: int, db: Session = Depends(get_db), admin: Principal = Depends(manage)):
    row = _custom_role(db, f"r{role_id}")
    _guard_role(admin, row.permissions)
    used = db.scalar(select(func.count()).select_from(PanelAccount).where(PanelAccount.role == f"r{role_id}"))
    if used:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{used} conta(s) usam esse perfil. Mude o perfil delas antes de excluir")
    audit(db, admin, "perfil_excluido", row.name)
    db.delete(row)
    db.commit()


# ---------- sessões ----------
@router.get("/sessions")
def list_sessions(db: Session = Depends(get_db), admin: Principal = Depends(manage)) -> list[dict]:
    names = {a.username: a.display_name for a in db.scalars(select(PanelAccount))}
    return [{**session_out(s, admin.session_id), "display_name": names.get(s.username)}
            for s in svc.open_sessions(db, svc.policy(db, get_settings()))]


@router.delete("/sessions/{session_id}", status_code=204)
def close_session(session_id: int, db: Session = Depends(get_db), admin: Principal = Depends(manage)):
    row = db.get(PanelSession, session_id)
    if row is None or row.revoked_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Sessão não encontrada")
    acct = db.scalar(select(PanelAccount).where(PanelAccount.username == row.username)) if row.kind == "acct" else None
    if acct is not None:
        _guard(admin, acct)
    elif row.kind != "self":
        _guard_full(admin)
    row.revoked_at, row.revoked_by = datetime.now(UTC), admin.username
    audit(db, admin, "sessao_encerrada", f"{row.username} ip={row.ip}")
    db.commit()


# ---------- política ----------
def _policy_out(pol: AccessPolicy) -> dict:
    return {k: getattr(pol, k) for k in PolicyIn.model_fields}


@router.get("/policy")
def get_policy(db: Session = Depends(get_db), _: Principal = Depends(manage)) -> dict:
    return _policy_out(svc.policy(db, get_settings()))


@router.put("/policy")
def save_policy(body: PolicyIn, db: Session = Depends(get_db), admin: Principal = Depends(manage)) -> dict:
    _guard_full(admin)
    before = _policy_out(svc.policy(db, get_settings()))
    pol = db.merge(AccessPolicy(id=1, **body.model_dump()))
    changed = {k: v for k, v in body.model_dump().items() if before[k] != v}
    audit(db, admin, "politica_alterada", str(changed))
    db.commit()
    return _policy_out(pol)


@router.get("/accounts/export")
def export_accounts(fmt: str = Query("pdf", pattern="^(csv|xlsx|pdf)$"), db: Session = Depends(get_db),
                    admin: Principal = Depends(manage)):
    """Relatório de acessos e permissões (revisão periódica de acessos)."""
    depts, names = {d.id: d.name for d in db.scalars(select(Department))}, _role_names(db)
    rows = []
    for a in db.scalars(select(PanelAccount).order_by(PanelAccount.username)):
        scope = ", ".join(depts.get(i, str(i)) for i in account_departments(a)) or "Todos os setores"
        rows.append([a.username, a.display_name, names.get(a.role, a.role), "AD" if a.auth == "ad" else "Local",
                     "Sim" if a.totp_enabled else "Não", "; ".join(PERMISSIONS[p] for p in sorted(account_permissions(a))), scope,
                     _state(a).capitalize(), svc.aware(a.expires_at), svc.aware(a.last_login_at)])
    cols = [Col("Login"), Col("Nome", width=1.3), Col("Perfil"), Col("Autenticação", width=0.9), Col("Duas etapas", width=0.7),
            Col("Permissões", width=3.6), Col("Setores", width=1.4), Col("Situação", width=0.8),
            Col("Válido até", "datetime", 1.1), Col("Último login", "datetime", 1.1)]
    audit(db, admin, "relatorio_exportado", f"acessos.{fmt} ({len(rows)} contas)")
    db.commit()
    return export(fmt, filename="acessos-e-permissoes", title="Acessos ao painel e permissões", cols=cols, rows=rows,
                  author=admin.username)
