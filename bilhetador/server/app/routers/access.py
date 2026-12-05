"""Acessos ao painel: contas, perfis, permissões e escopo por setor."""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Department, PanelAccount
from app.schemas import AccountIn, AccountUpdate, PasswordIn
from app.security import (PERMISSIONS, ROLE_PRESETS, Principal, account_departments, account_permissions, audit,
                          hash_password, require)
from app.services.exporter import Col, export
from app.services.ingest import normalize_username

router = APIRouter(prefix="/api/v1/access", tags=["acessos"])
manage = require("gerir_acessos")


def _out(a: PanelAccount) -> dict:
    return {"id": a.id, "username": a.username, "display_name": a.display_name, "email": a.email, "auth": a.auth,
            "role": a.role, "permissions": sorted(account_permissions(a)), "department_ids": list(account_departments(a)),
            "active": a.active, "has_password": bool(a.password_hash), "created_at": a.created_at,
            "last_login_at": a.last_login_at}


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


@router.get("/meta")
def meta(_: Principal = Depends(manage)) -> dict:
    return {"permissions": [{"key": k, "label": v} for k, v in PERMISSIONS.items()],
            "roles": [{"key": k, "label": label, "permissions": sorted(perms)} for k, (label, perms) in ROLE_PRESETS.items()]}


@router.get("/accounts")
def list_accounts(db: Session = Depends(get_db), _: Principal = Depends(manage)) -> list[dict]:
    return [_out(a) for a in db.scalars(select(PanelAccount).order_by(PanelAccount.username))]


@router.post("/accounts", status_code=201)
def create_account(body: AccountIn, db: Session = Depends(get_db), admin: Principal = Depends(manage)) -> dict:
    if body.auth == "local" and not body.password:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Conta local precisa de senha (mínimo 10 caracteres)")
    a = PanelAccount(username=normalize_username(body.username), display_name=body.display_name, email=body.email,
                     auth=body.auth, role=body.role, permissions=_clean_perms(body.permissions),
                     department_ids=_clean_depts(db, body.department_ids), active=body.active,
                     password_hash=hash_password(body.password) if body.auth == "local" and body.password else None)
    db.add(a)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um acesso para esse login") from None
    audit(db, admin, "acesso_criado", f"{a.username} perfil={a.role} auth={a.auth}")
    db.commit()
    return _out(a)


@router.patch("/accounts/{acct_id}")
def update_account(acct_id: int, body: AccountUpdate, db: Session = Depends(get_db),
                   admin: Principal = Depends(manage)) -> dict:
    a = _get(db, acct_id)
    changes = body.model_dump(exclude_unset=True)
    if a.username == admin.username and (changes.get("active") is False
                                         or (changes.get("role") not in (None, "admin") and admin.kind == "acct")):
        raise HTTPException(status.HTTP_409_CONFLICT, "Você não pode desativar nem rebaixar o seu próprio acesso")
    for field in ("display_name", "email"):
        if field in changes:
            setattr(a, field, (changes[field] or "").strip() or None)
    if changes.get("auth"):
        a.auth = changes["auth"]
        if a.auth == "ad":
            a.password_hash = None
    if changes.get("role"):
        a.role = changes["role"]
    if changes.get("permissions") is not None:
        a.permissions = _clean_perms(changes["permissions"])
    if changes.get("department_ids") is not None:
        a.department_ids = _clean_depts(db, changes["department_ids"])
    if changes.get("active") is not None:
        a.active = changes["active"]
    if a.auth == "local" and not a.password_hash:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Defina uma senha antes de usar login local")
    audit(db, admin, "acesso_alterado", f"{a.username}: {changes}")
    db.commit()
    return _out(a)


@router.post("/accounts/{acct_id}/password", status_code=204)
def set_password(acct_id: int, body: PasswordIn, db: Session = Depends(get_db), admin: Principal = Depends(manage)):
    a = _get(db, acct_id)
    a.password_hash = hash_password(body.password)
    a.auth = "local"
    audit(db, admin, "acesso_senha_definida", a.username)
    db.commit()


@router.delete("/accounts/{acct_id}", status_code=204)
def delete_account(acct_id: int, db: Session = Depends(get_db), admin: Principal = Depends(manage)):
    a = _get(db, acct_id)
    if a.username == admin.username:
        raise HTTPException(status.HTTP_409_CONFLICT, "Você não pode excluir o seu próprio acesso")
    audit(db, admin, "acesso_excluido", a.username)
    db.delete(a)
    db.commit()


@router.get("/accounts/export")
def export_accounts(fmt: str = Query("pdf", pattern="^(csv|xlsx|pdf)$"), db: Session = Depends(get_db),
                    admin: Principal = Depends(manage)):
    """Relatório de acessos e permissões (revisão periódica de acessos)."""
    depts = {d.id: d.name for d in db.scalars(select(Department))}
    rows = []
    for a in db.scalars(select(PanelAccount).order_by(PanelAccount.username)):
        scope = ", ".join(depts.get(i, str(i)) for i in account_departments(a)) or "Todos os setores"
        rows.append([a.username, a.display_name, ROLE_PRESETS.get(a.role, (a.role,))[0], "AD" if a.auth == "ad" else "Local",
                     "; ".join(PERMISSIONS[p] for p in sorted(account_permissions(a))), scope,
                     "Ativo" if a.active else "Desativado", a.last_login_at])
    cols = [Col("Login"), Col("Nome", width=1.3), Col("Perfil"), Col("Autenticação", width=0.8),
            Col("Permissões", width=4), Col("Setores", width=1.4), Col("Situação", width=0.8),
            Col("Último login", "datetime", 1.2)]
    audit(db, admin, "relatorio_exportado", f"acessos.{fmt} ({len(rows)} contas)")
    db.commit()
    return export(fmt, filename="acessos-e-permissoes", title="Acessos ao painel e permissões", cols=cols, rows=rows,
                  author=admin.username)
