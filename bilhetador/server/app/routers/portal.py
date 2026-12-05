"""Portal do usuário (o próprio consumo) e pedidos de reembolso."""
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Department, GroupMember, PrintJob, Printer, PrintServer, RefundRequest, User, UserGroup
from app.schemas import DecisionIn, RefundIn
from app.security import Principal, any_principal, audit, require
from app.services import reports
from app.services import users as user_svc
from app.services.periods import local_range, month_bounds, today_local

router = APIRouter(prefix="/api/v1", tags=["portal e reembolsos"])
REFUND_WINDOW_DAYS = 30
OPEN = ("pendente", "aprovado")


def _me(db: Session, who: Principal) -> User:
    user = db.scalar(select(User).where(User.username == who.username))
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            "Seu login ainda não tem impressões registradas. Elas aparecem aqui após a primeira impressão.")
    return user


def _refund_out(r: RefundRequest, user: User | None = None, job: PrintJob | None = None, printer: str | None = None) -> dict:
    return {"id": r.id, "job_id": r.job_id, "user_id": r.user_id, "username": user.username if user else None,
            "display_name": user.display_name if user else None, "reason": r.reason, "amount": r.amount,
            "status": r.status, "requested_by": r.requested_by, "created_at": r.created_at, "decided_by": r.decided_by,
            "decided_at": r.decided_at, "decision_comment": r.decision_comment,
            "job": {"printed_at": job.printed_at, "document": job.document, "total_pages": job.total_pages,
                    "printer": printer, "cost": job.cost} if job else None}


# ---------- portal ----------
@router.get("/me/summary")
def my_summary(db: Session = Depends(get_db), who: Principal = Depends(any_principal)) -> dict:
    user = _me(db, who)
    today = today_local()
    m_start, m_end = month_bounds(today)
    dept = db.get(Department, user.department_id) if user.department_id else None
    groups = db.scalars(select(UserGroup.name).join(GroupMember, GroupMember.group_id == UserGroup.id)
                        .where(GroupMember.user_id == user.id).order_by(UserGroup.name)).all()
    month = reports.kpis(db, m_start, m_end, user.id)
    quota = user.monthly_page_quota or (dept.monthly_page_quota if dept else None)
    refunds = db.scalars(select(RefundRequest).where(RefundRequest.user_id == user.id)
                         .order_by(RefundRequest.created_at.desc()).limit(20)).all()
    return {
        "user": {"username": user.username, "display_name": user.display_name, "email": user.email,
                 "department": dept.name if dept else None, "groups": list(groups), "restricted": user.restricted},
        "month": month, "quota": quota,
        "quota_pct": round(100 * month["pages"] / quota, 1) if quota else None,
        "balance": user_svc.balances(db, [user])[user.id],
        "daily": reports.daily(db, today - timedelta(days=29), today, user.id),
        "top_printers": reports.grouped(db, m_start, m_end, "printer", 5, user.id),
        "refunds": [_refund_out(r) for r in refunds],
        "refund_window_days": REFUND_WINDOW_DAYS,
    }


@router.get("/me/jobs")
def my_jobs(start: date | None = None, end: date | None = None, q: str | None = Query(None, max_length=100),
            page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200), db: Session = Depends(get_db),
            who: Principal = Depends(any_principal)) -> dict:
    user = _me(db, who)
    end = end or today_local()
    start = start or end.replace(day=1)
    lo, hi = local_range(start, end)
    stmt = (select(PrintJob, Printer.name, PrintServer.name).join(Printer, Printer.id == PrintJob.printer_id)
            .join(PrintServer, PrintServer.id == PrintJob.server_id)
            .where(PrintJob.user_id == user.id, PrintJob.printed_at >= lo, PrintJob.printed_at < hi))
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(func.lower(PrintJob.document).like(like) | func.lower(Printer.name).like(like))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(PrintJob.printed_at.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    refunded = dict(db.execute(select(RefundRequest.job_id, RefundRequest.status)
                               .where(RefundRequest.job_id.in_([j.id for j, _, _ in rows]))).all()) if rows else {}
    limit = datetime.now(UTC) - timedelta(days=REFUND_WINDOW_DAYS)
    return {"total": total, "page": page, "page_size": page_size, "items": [
        {"id": j.id, "printed_at": j.printed_at, "printer": pn, "server": sn, "document": j.document,
         "client_host": j.client_host, "pages": j.pages, "copies": j.copies, "total_pages": j.total_pages,
         "color": j.color, "duplex": j.duplex, "cost": j.cost, "refund_status": refunded.get(j.id),
         "can_refund": j.id not in refunded and j.cost > 0 and _aware(j.printed_at) >= limit}
        for j, pn, sn in rows]}


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _create(db: Session, job: PrintJob, reason: str, actor: str) -> RefundRequest:
    if db.scalar(select(RefundRequest.id).where(RefundRequest.job_id == job.id, RefundRequest.status.in_(OPEN))):
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um pedido de reembolso para essa impressão")
    r = RefundRequest(job_id=job.id, user_id=job.user_id, reason=reason.strip(), requested_by=actor,
                      amount=Decimal(job.cost).quantize(Decimal("0.01")))
    db.add(r)
    db.flush()
    return r


@router.post("/me/refunds", status_code=201)
def request_refund(body: RefundIn, db: Session = Depends(get_db), who: Principal = Depends(any_principal)) -> dict:
    user = _me(db, who)
    job = db.get(PrintJob, body.job_id)
    if job is None or job.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Impressão não encontrada")
    if _aware(job.printed_at) < datetime.now(UTC) - timedelta(days=REFUND_WINDOW_DAYS):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Só é possível pedir reembolso até {REFUND_WINDOW_DAYS} dias após a impressão")
    r = _create(db, job, body.reason, who.username)
    audit(db, who, "reembolso_pedido", f"trabalho {job.id}: {body.reason}")
    db.commit()
    return _refund_out(r)


# ---------- gestão de reembolsos ----------
@router.get("/refunds")
def list_refunds(status_: str | None = Query(None, alias="status", pattern="^(pendente|aprovado|recusado)$"),
                 db: Session = Depends(get_db), who: Principal = Depends(require("gerir_reembolsos"))) -> list[dict]:
    stmt = (select(RefundRequest, User, PrintJob, Printer.name).join(User, User.id == RefundRequest.user_id)
            .join(PrintJob, PrintJob.id == RefundRequest.job_id).join(Printer, Printer.id == PrintJob.printer_id))
    if status_:
        stmt = stmt.where(RefundRequest.status == status_)
    if who.departments:
        stmt = stmt.where(User.department_id.in_(who.departments))
    rows = db.execute(stmt.order_by(RefundRequest.created_at.desc()).limit(500)).all()
    return [_refund_out(r, u, j, pn) for r, u, j, pn in rows]


def _decide(db: Session, r: RefundRequest, approve: bool, comment: str | None, who: Principal) -> None:
    if r.status != "pendente":
        raise HTTPException(status.HTTP_409_CONFLICT, "Esse pedido já foi decidido")
    user = db.get(User, r.user_id)
    if who.departments and user.department_id not in who.departments:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pedido não encontrado")
    r.status = "aprovado" if approve else "recusado"
    r.decided_by, r.decided_at = who.username, datetime.now(UTC)
    r.decision_comment = (comment or "").strip() or None
    if approve:
        user_svc.add_credit(db, user, r.amount, f"Reembolso da impressão {r.job_id}: {r.reason}"[:255], who.username)
    audit(db, who, "reembolso_aprovado" if approve else "reembolso_recusado",
          f"{user.username} trabalho {r.job_id} R$ {r.amount}")


@router.post("/refunds/{rid}/decide")
def decide_refund(rid: int, body: DecisionIn, db: Session = Depends(get_db),
                  who: Principal = Depends(require("gerir_reembolsos"))) -> dict:
    r = db.get(RefundRequest, rid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pedido não encontrado")
    _decide(db, r, body.approve, body.comment, who)
    db.commit()
    return _refund_out(r)


@router.post("/refunds", status_code=201)
def refund_job(body: RefundIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_reembolsos"))) -> dict:
    """Reembolso direto pelo gestor, a partir do detalhe da impressão."""
    job = db.get(PrintJob, body.job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Impressão não encontrada")
    r = _create(db, job, body.reason, who.username)
    _decide(db, r, True, "Reembolso direto", who)
    db.commit()
    return _refund_out(r)
