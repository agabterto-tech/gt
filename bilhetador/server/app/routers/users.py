"""Gestão de usuários: cadastro, edição, saldo, ações em lote, importação e exportação."""
from datetime import timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import BalanceTransaction, Department, PrintJob, Printer, PrintServer, User
from app.routers.reports import _csv, _money
from app.schemas import (
    AdjustIn,
    BulkIn,
    ImportIn,
    Page,
    UserCreate,
    UserListItem,
    UserOut,
    UserUpdate,
)
from app.security import Principal, audit, current_principal, require_admin
from app.services import reports, users as svc
from app.services.ingest import normalize_username
from app.services.periods import local_range, month_bounds, today_local

router = APIRouter(prefix="/api/v1/users", tags=["usuários"])


def _get(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Usuário não encontrado")
    return user


def _check_department(db: Session, department_id: int | None) -> None:
    if department_id is not None and db.get(Department, department_id) is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Setor inexistente")


def _list_query(q: str | None, department_id: int | None, active: bool | None, quota: str | None,
                start, end, restricted: bool | None = None, source: str | None = None,
                min_pages: int | None = None, max_pages: int | None = None):
    lo, hi = local_range(start, end)
    usage = (select(PrintJob.user_id.label("user_id"), func.sum(PrintJob.total_pages).label("pages"),
                    func.sum(PrintJob.cost).label("cost"))
             .where(PrintJob.printed_at >= lo, PrintJob.printed_at < hi).group_by(PrintJob.user_id).subquery())
    pages = func.coalesce(usage.c.pages, 0)
    cost = func.coalesce(usage.c.cost, 0)
    stmt = (select(User, Department.name, pages, cost)
            .outerjoin(Department, Department.id == User.department_id)
            .outerjoin(usage, usage.c.user_id == User.id))
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(or_(func.lower(User.username).like(like), func.lower(User.display_name).like(like),
                              func.lower(User.email).like(like), func.lower(User.id_number).like(like)))
    if department_id == 0:
        stmt = stmt.where(User.department_id.is_(None))
    elif department_id:
        stmt = stmt.where(User.department_id == department_id)
    if active is not None:
        stmt = stmt.where(User.active.is_(active))
    if quota == "with":
        stmt = stmt.where(User.monthly_page_quota.is_not(None))
    elif quota == "without":
        stmt = stmt.where(User.monthly_page_quota.is_(None))
    elif quota == "exceeded":
        stmt = stmt.where(User.monthly_page_quota.is_not(None), pages >= User.monthly_page_quota)
    elif quota == "nearing":
        stmt = stmt.where(User.monthly_page_quota.is_not(None), pages >= User.monthly_page_quota * 0.8,
                          pages < User.monthly_page_quota)
    if restricted is not None:
        stmt = stmt.where(User.restricted.is_(restricted))
    if source:
        stmt = stmt.where(User.source == source)
    if min_pages is not None:
        stmt = stmt.where(pages >= min_pages)
    if max_pages is not None:
        stmt = stmt.where(pages <= max_pages)
    return stmt, pages, cost


@router.get("", response_model=Page[UserListItem])
def list_users(q: str | None = Query(None, max_length=100), department_id: int | None = None,
               active: bool | None = None, quota: str | None = Query(None, pattern="^(with|without|exceeded|nearing)$"),
               restricted: bool | None = None, source: str | None = Query(None, pattern="^(auto|ad|manual)$"),
               min_pages: int | None = Query(None, ge=0), max_pages: int | None = Query(None, ge=0),
               sort: str = Query("username", pattern="^(username|name|pages|cost)$"),
               page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500),
               db: Session = Depends(get_db), _: Principal = Depends(current_principal)):
    start, end = month_bounds(today_local())
    stmt, pages, cost = _list_query(q, department_id, active, quota, start, end, restricted, source, min_pages, max_pages)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    order = {"username": User.username, "name": func.lower(func.coalesce(User.display_name, User.username)),
             "pages": pages.desc(), "cost": cost.desc()}[sort]
    rows = db.execute(stmt.order_by(order, User.username).offset((page - 1) * page_size).limit(page_size)).all()
    bal = svc.balances(db, [r[0] for r in rows])
    items = [UserListItem(**UserOut.model_validate(u).model_dump(), department=dept, month_pages=int(p),
                          month_cost=Decimal(c).quantize(Decimal("0.01")), balance=bal[u.id])
             for u, dept, p, c in rows]
    return Page[UserListItem](items=items, total=total, page=page, page_size=page_size)


@router.get("/export")
def export_users(db: Session = Depends(get_db), _: Principal = Depends(current_principal)):
    start, end = month_bounds(today_local())
    stmt, _pages, _cost = _list_query(None, None, None, None, start, end)
    rows = db.execute(stmt.order_by(User.username)).all()
    bal = svc.balances(db, [r[0] for r in rows])
    return _csv("usuarios.csv",
                ["usuario", "nome", "email", "setor", "centro_custo", "matricula", "cota", "ativo", "restrito",
                 "paginas_mes", "custo_mes", "saldo"],
                ([u.username, u.display_name, u.email, dept, u.cost_center, u.id_number, u.monthly_page_quota,
                  "sim" if u.active else "nao", "sim" if u.restricted else "nao", int(p), _money(c),
                  _money(bal[u.id]) if bal[u.id] is not None else ""] for u, dept, p, c in rows))


@router.post("", response_model=UserOut, status_code=201)
def create_user(body: UserCreate, db: Session = Depends(get_db), admin: Principal = Depends(require_admin)):
    username = normalize_username(body.username)
    _check_department(db, body.department_id)
    if db.scalar(select(User.id).where(User.username == username)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um usuário com esse login")
    user = User(**{**body.model_dump(exclude={"username"}), "username": username}, source="manual")
    db.add(user)
    audit(db, admin, "usuario_criado", username)
    db.commit()
    return user


@router.post("/bulk")
def bulk_action(body: BulkIn, db: Session = Depends(get_db), admin: Principal = Depends(require_admin)) -> dict:
    users = db.scalars(select(User).where(User.id.in_(body.ids))).all()
    if not users:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nenhum usuário encontrado")
    action, value = body.action, body.value
    try:
        if action == "set_quota":
            quota = int(value or "")
            if quota < 0:
                raise ValueError
        elif action == "set_department":
            dept_id = int(value or "")
            _check_department(db, dept_id)
        elif action == "add_credit":
            amount = Decimal((value or "").replace(",", "."))
            if abs(amount) > 100000:
                raise ValueError
    except (ValueError, ArithmeticError):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Valor inválido para a ação") from None
    for u in users:
        if action == "set_quota":
            u.monthly_page_quota = quota
        elif action == "clear_quota":
            u.monthly_page_quota = None
        elif action == "activate":
            u.active = True
        elif action == "deactivate":
            u.active = False
        elif action == "set_department":
            u.department_id = dept_id
        elif action == "set_restricted":
            u.restricted = True
        elif action == "clear_restricted":
            u.restricted = False
        elif action == "add_credit":
            svc.add_credit(db, u, amount, body.comment, admin.username)
    audit(db, admin, "usuarios_em_lote", f"{action}={value} em {len(users)} usuários")
    db.commit()
    return {"affected": len(users)}


@router.post("/import")
def import_users(body: ImportIn, db: Session = Depends(get_db), admin: Principal = Depends(require_admin)) -> dict:
    result = svc.import_csv(db, body.csv, body.update_existing, admin.username)
    audit(db, admin, "usuarios_importados", f"{result['created']} novos, {result['updated']} atualizados")
    db.commit()
    return result


@router.get("/{user_id}")
def user_detail(user_id: int, db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> dict:
    user = _get(db, user_id)
    today = today_local()
    m_start, m_end = month_bounds(today)
    d_start = today - timedelta(days=29)
    jobs = db.execute(
        select(PrintJob, Printer.name, PrintServer.name)
        .join(Printer, Printer.id == PrintJob.printer_id).join(PrintServer, PrintServer.id == PrintJob.server_id)
        .where(PrintJob.user_id == user_id).order_by(PrintJob.printed_at.desc()).limit(20)).all()
    txs = db.scalars(select(BalanceTransaction).where(BalanceTransaction.user_id == user_id)
                     .order_by(BalanceTransaction.at.desc()).limit(30)).all()
    dept = db.get(Department, user.department_id) if user.department_id else None
    return {
        "user": {**UserOut.model_validate(user).model_dump(), "department": dept.name if dept else None,
                 "quota_department": dept.monthly_page_quota if dept else None,
                 "balance": svc.balances(db, [user])[user.id], "created_at": user.created_at},
        "month": reports.kpis(db, m_start, m_end, user_id),
        "daily": reports.daily(db, d_start, today, user_id),
        "top_printers": reports.grouped(db, d_start, today, "printer", 5, user_id),
        "recent_jobs": [{"id": j.id, "printed_at": j.printed_at, "printer": pn, "server": sn, "document": j.document,
                         "total_pages": j.total_pages, "color": j.color, "cost": j.cost} for j, pn, sn in jobs],
        "transactions": [{"id": t.id, "at": t.at, "amount": t.amount, "comment": t.comment, "actor": t.actor}
                         for t in txs],
    }


@router.patch("/{user_id}", response_model=UserOut)
def update_user(user_id: int, body: UserUpdate, db: Session = Depends(get_db),
                admin: Principal = Depends(require_admin)):
    user = _get(db, user_id)
    changes = body.model_dump(exclude_unset=True)
    if changes.get("department_id") is not None:
        _check_department(db, changes["department_id"])
    for field, value in changes.items():
        if isinstance(value, str):
            value = value.strip() or None
        if field in ("restricted", "active") and value is None:
            continue
        setattr(user, field, value)
    audit(db, admin, "usuario_alterado", f"{user.username}: {changes}")
    db.commit()
    return user


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(user_id: int, db: Session = Depends(get_db), admin: Principal = Depends(require_admin)):
    user = _get(db, user_id)
    if db.scalar(select(func.count()).select_from(PrintJob).where(PrintJob.user_id == user_id)):
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "O usuário tem histórico de impressões e não pode ser excluído. Desative-o.")
    for tx in db.scalars(select(BalanceTransaction).where(BalanceTransaction.user_id == user_id)):
        db.delete(tx)
    audit(db, admin, "usuario_excluido", user.username)
    db.delete(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Não foi possível excluir o usuário") from None


@router.post("/{user_id}/adjust", status_code=201)
def adjust_balance(user_id: int, body: AdjustIn, db: Session = Depends(get_db),
                   admin: Principal = Depends(require_admin)) -> dict:
    user = _get(db, user_id)
    if body.amount == 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Informe um valor diferente de zero")
    svc.add_credit(db, user, body.amount, body.comment, admin.username)
    audit(db, admin, "saldo_ajustado", f"{user.username}: {body.amount} ({body.comment or ''})")
    db.commit()
    return {"balance": svc.balances(db, [user])[user.id]}
