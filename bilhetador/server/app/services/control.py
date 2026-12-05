"""Controle de impressão: avalia regras, cota e saldo quando o trabalho chega na fila."""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import ControlledJob, Department, GroupMember, Printer, PrintJob, PrintRule, PrintServer, User
from app.schemas import AgentControlSync, AgentQueuedJob
from app.services import users as user_svc
from app.services.ingest import _get_or_create_user, normalize_username
from app.services.periods import local_range, month_bounds, today_local, tz
from app.services.pricing import job_cost

MODES = ("off", "monitor", "enforce", "release")
MODE_LABELS = {"off": "Desligado", "monitor": "Só monitorar (simulação)", "enforce": "Aplicar regras",
               "release": "Reter até liberar"}
CONDITION_LABELS = {"always": "Sempre", "quota_exceeded": "Cota do mês estourada com este trabalho",
                    "no_balance": "Saldo insuficiente", "restricted": "Usuário marcado como restrito"}
ACTION_LABELS = {"deny": "Bloquear", "hold": "Reter até o usuário liberar", "allow": "Permitir (exceção)"}
STATUS_LABELS = {"held": "Aguardando liberação", "released": "Liberada", "allowed": "Permitida", "denied": "Bloqueada",
                 "cancelled": "Cancelada", "expired": "Expirada", "gone": "Saiu da fila", "simulated": "Simulação"}
OPEN = ("held",)


@dataclass
class Decision:
    action: str          # release | hold | delete
    status: str          # allowed | held | denied
    reason: str | None = None
    rule_id: int | None = None


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _month_pages(db: Session, user: User) -> int:
    start, end = month_bounds(today_local())
    lo, hi = local_range(start, end)
    return int(db.scalar(select(func.coalesce(func.sum(PrintJob.total_pages), 0))
                         .where(PrintJob.user_id == user.id, PrintJob.printed_at >= lo, PrintJob.printed_at < hi)) or 0)


def _quota(db: Session, user: User) -> int | None:
    if user.monthly_page_quota:
        return user.monthly_page_quota
    dept = db.get(Department, user.department_id) if user.department_id else None
    return dept.monthly_page_quota if dept else None


def _in_scope(db: Session, rule: PrintRule, user: User, printer: Printer | None) -> bool:
    if rule.scope_kind == "all":
        return True
    if rule.scope_kind == "department":
        return user.department_id == rule.scope_id
    if rule.scope_kind == "user":
        return user.id == rule.scope_id
    if rule.scope_kind == "printer":
        return printer is not None and printer.id == rule.scope_id
    if rule.scope_kind == "group":
        return db.scalar(select(GroupMember.id).where(GroupMember.group_id == rule.scope_id,
                                                      GroupMember.user_id == user.id)) is not None
    return False


def _outside(window: str, when: datetime) -> bool:
    a, b = window.split("-")
    t = _aware(when).astimezone(tz()).strftime("%H:%M")
    return not (a <= t < b) if a <= b else not (t >= a or t < b)


def evaluate(db: Session, user: User, printer: Printer | None, job: AgentQueuedJob, cost: Decimal, mode: str) -> Decision:
    """Primeira regra que casa decide. Sem regra: libera (ou retém, no modo "reter até liberar")."""
    pages = job.pages * job.copies
    cache: dict[str, object] = {}

    def condition_ok(cond: str) -> bool:
        if cond == "always":
            return True
        if cond == "restricted":
            return bool(user.restricted)
        if cond == "quota_exceeded":
            quota = _quota(db, user)
            if not quota:
                return False
            used = cache.setdefault("used", _month_pages(db, user))
            return used + pages > quota
        if cond == "no_balance":
            bal = cache.setdefault("bal", user_svc.balances(db, [user])[user.id])
            return bal is not None and Decimal(bal) - cost < 0
        return False

    rules = db.scalars(select(PrintRule).where(PrintRule.active.is_(True)).order_by(PrintRule.priority, PrintRule.id)).all()
    for r in rules:
        if not _in_scope(db, r, user, printer):
            continue
        if r.color == "color" and job.color is not True or r.color == "mono" and job.color is True:
            continue
        if r.min_pages and pages < r.min_pages:
            continue
        if r.document_contains and r.document_contains.lower() not in (job.document or "").lower():
            continue
        if r.outside_hours and not _outside(r.outside_hours, job.submitted_at):
            continue
        if not condition_ok(r.condition):
            continue
        msg = r.message or f"Regra: {r.name}"
        if r.action == "deny":
            return Decision("delete", "denied", msg, r.id)
        if r.action == "hold":
            return Decision("hold", "held", msg, r.id)
        return Decision("release", "allowed", msg, r.id)
    if mode == "release":
        return Decision("hold", "held", "Fila com liberação: confirme no portal para imprimir")
    return Decision("release", "allowed")


def _key(printer: str, job_id: int, submitted: datetime) -> tuple:
    return (printer.lower(), job_id, _aware(submitted).replace(microsecond=0))


def sync(db: Session, server: PrintServer, body: AgentControlSync, settings: Settings) -> dict:
    """Recebe o que está na fila e devolve o que o agente deve fazer com cada trabalho."""
    now = datetime.now(UTC)
    printers = {p.name.lower(): p for p in db.scalars(select(Printer).where(Printer.server_id == server.id))}
    decisions: list[dict] = []
    users: dict[str, User] = {}
    seen: set[int] = set()       # já respondidos nesta chamada

    for j in body.new:
        printer = printers.get(j.printer.lower())
        mode = printer.control_mode if printer else "off"
        submitted = _aware(j.submitted_at).replace(microsecond=0)
        existing = db.scalar(select(ControlledJob).where(
            ControlledJob.server_id == server.id, ControlledJob.printer_name == j.printer,
            ControlledJob.spool_job_id == j.job_id, ControlledJob.submitted_at == submitted))
        if existing is not None:   # reenvio (ex.: resposta perdida): devolve a mesma decisão
            again = {"held": "hold", "denied": "delete", "cancelled": "delete", "expired": "delete"}.get(existing.status, "release")
            decisions.append({"printer": j.printer, "job_id": j.job_id, "action": again, "message": existing.reason})
            seen.add(existing.id)
            continue
        if mode == "off":
            decisions.append({"printer": j.printer, "job_id": j.job_id, "action": "release", "message": None})
            continue
        username = normalize_username(j.user)
        user = _get_or_create_user(db, username, users)
        pages = j.pages * j.copies
        cost = job_cost(printer, pages, j.color, settings) if printer else Decimal(0)
        d = evaluate(db, user, printer, j, cost, mode)
        status = "simulated" if mode == "monitor" else d.status
        cj = ControlledJob(server_id=server.id, printer_id=printer.id if printer else None, printer_name=j.printer,
                           spool_job_id=j.job_id, submitted_at=submitted, user_id=user.id, username=username,
                           document=j.document, client_host=j.client, pages=pages, color=j.color, cost=cost,
                           mode=mode, status=status, rule_id=d.rule_id, seen_at=now,
                           reason=(f"Simulação: {ACTION_VERB[d.action]}" + (f" ({d.reason})" if d.reason else ""))
                           if mode == "monitor" else d.reason,
                           decided_at=None if d.status == "held" else now, decided_by="regras")
        db.add(cj)
        db.flush()
        seen.add(cj.id)
        action = "release" if mode == "monitor" else d.action
        decisions.append({"printer": j.printer, "job_id": j.job_id, "action": action, "message": d.reason})

    # trabalhos retidos: liberados/cancelados no portal, expirados ou que sumiram da fila
    present = {_key(r.printer, r.job_id, r.submitted_at) for r in body.present}
    hold_limit = now - timedelta(hours=settings.control_hold_hours)
    open_jobs = db.scalars(select(ControlledJob).where(ControlledJob.server_id == server.id,
                                                       ControlledJob.status.in_(("held", "released", "cancelled", "expired", "denied")),
                                                       ControlledJob.seen_at >= now - timedelta(days=3))).all()
    for cj in open_jobs:
        if cj.id in seen:
            continue
        k = _key(cj.printer_name, cj.spool_job_id, cj.submitted_at)
        if k not in present:
            if cj.status == "held":
                cj.status, cj.decided_at, cj.reason = "gone", now, "Removida da fila no servidor"
            continue
        if cj.status == "held" and _aware(cj.seen_at) < hold_limit:
            cj.status, cj.decided_at, cj.decided_by = "expired", now, "sistema"
            cj.reason = f"Não liberada em {settings.control_hold_hours} h"
        action = {"released": "release", "cancelled": "delete", "expired": "delete", "denied": "delete"}.get(cj.status)
        if action:
            decisions.append({"printer": cj.printer_name, "job_id": cj.spool_job_id, "action": action, "message": cj.reason})
    if body.agent_version:
        server.agent_version = body.agent_version
    server.last_seen_at = now
    db.commit()
    return {"decisions": decisions}


ACTION_VERB = {"release": "seria liberada", "hold": "seria retida", "delete": "seria bloqueada"}


def agent_config(db: Session, server: PrintServer, settings: Settings) -> dict:
    queues = db.execute(select(Printer.name, Printer.control_mode).where(
        Printer.server_id == server.id, Printer.control_mode != "off", Printer.active.is_(True))).all()
    return {"queues": [{"name": n, "mode": m} for n, m in queues], "poll_seconds": settings.control_poll_seconds,
            "fail_open_seconds": settings.control_fail_open_seconds, "hold_hours": settings.control_hold_hours}


def job_out(cj: ControlledJob) -> dict:
    return {"id": cj.id, "printer": cj.printer_name, "printer_id": cj.printer_id, "username": cj.username,
            "user_id": cj.user_id, "document": cj.document, "client_host": cj.client_host, "pages": cj.pages,
            "color": cj.color, "cost": cj.cost, "mode": cj.mode, "status": cj.status,
            "status_label": STATUS_LABELS.get(cj.status, cj.status), "reason": cj.reason, "rule_id": cj.rule_id,
            "submitted_at": cj.submitted_at, "seen_at": cj.seen_at, "decided_by": cj.decided_by,
            "decided_at": cj.decided_at}


def decide(cj: ControlledJob, release: bool, actor: str) -> None:
    cj.status = "released" if release else "cancelled"
    cj.decided_by, cj.decided_at = actor, datetime.now(UTC)
