"""Consultas agregadas para dashboard, relatórios e cotas."""
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Department, GroupMember, PrintJob, Printer, PrintServer, User, UserGroup
from app.services.periods import local_day, local_range, month_bounds

GroupBy = Literal["user", "department", "printer", "server", "client", "day", "month", "group"]

_color_pages = func.coalesce(func.sum(case((PrintJob.color.is_(True), PrintJob.total_pages), else_=0)), 0)
_total_pages = func.coalesce(func.sum(PrintJob.total_pages), 0)
_total_cost = func.coalesce(func.sum(PrintJob.cost), 0)
_jobs = func.count(PrintJob.id)


def job_conditions(*, user_id: int | None = None, printer_id: int | None = None, server_id: int | None = None,
                   department_id: int | None = None, color: bool | None = None, duplex: bool | None = None,
                   min_pages: int | None = None, max_pages: int | None = None, document: str | None = None,
                   client_host: str | None = None, group_id: int | None = None) -> tuple:
    """Filtros sobre colunas de PrintJob, compartilhados por painel, relatórios e extrato."""
    c = []
    for col, val in ((PrintJob.user_id, user_id), (PrintJob.printer_id, printer_id), (PrintJob.server_id, server_id),
                     (PrintJob.department_id, department_id)):
        if val:
            c.append(col == val)
    if color is not None:
        c.append(PrintJob.color.is_(color))
    if duplex is not None:
        c.append(PrintJob.duplex.is_(duplex))
    if min_pages is not None:
        c.append(PrintJob.total_pages >= min_pages)
    if max_pages is not None:
        c.append(PrintJob.total_pages <= max_pages)
    if document:
        c.append(func.lower(PrintJob.document).like(f"%{document.lower()}%"))
    if client_host:
        c.append(func.lower(PrintJob.client_host).like(f"%{client_host.lower()}%"))
    if group_id:
        c.append(PrintJob.user_id.in_(select(GroupMember.user_id).where(GroupMember.group_id == group_id)))
    return tuple(c)


def _in_period(start: date, end: date, user_id: int | None = None, where: tuple = ()):
    lo, hi = local_range(start, end)
    conds = [PrintJob.printed_at >= lo, PrintJob.printed_at < hi, *where]
    if user_id is not None:
        conds.append(PrintJob.user_id == user_id)
    return tuple(conds)


def kpis(db: Session, start: date, end: date, user_id: int | None = None, where: tuple = ()) -> dict:
    row = db.execute(
        select(_jobs, _total_pages, _color_pages, _total_cost,
               func.count(func.distinct(PrintJob.user_id)),
               func.count(func.distinct(PrintJob.printer_id)))
        .where(*_in_period(start, end, user_id, where))
    ).one()
    jobs, pages, color, cost, users, printers = row
    return {
        "jobs": jobs,
        "pages": int(pages),
        "color_pages": int(color),
        "mono_pages": int(pages) - int(color),
        "color_pct": round(100 * int(color) / int(pages), 1) if pages else 0.0,
        "cost": Decimal(cost).quantize(Decimal("0.01")),
        "active_users": users,
        "active_printers": printers,
    }


def daily(db: Session, start: date, end: date, user_id: int | None = None, where: tuple = ()) -> list[dict]:
    day = local_day(db, PrintJob.printed_at).label("day")
    rows = db.execute(
        select(day, _total_pages, _color_pages, _total_cost)
        .where(*_in_period(start, end, user_id, where)).group_by(day).order_by(day)
    ).all()
    by_day = {str(r[0]): r for r in rows}
    out, cur = [], start
    while cur <= end:
        r = by_day.get(cur.isoformat())
        pages, color, cost = (int(r[1]), int(r[2]), Decimal(r[3])) if r else (0, 0, Decimal(0))
        out.append({"day": cur.isoformat(), "pages": pages, "color_pages": color,
                    "mono_pages": pages - color, "cost": cost.quantize(Decimal("0.01"))})
        cur += timedelta(days=1)
    return out


def _grouped_flat(db: Session, start: date, end: date, by: str, limit: int | None, user_id: int | None,
                  where: tuple) -> list[dict]:
    """Agrupamentos sem cadastro próprio: estação, dia e mês."""
    key = func.coalesce(PrintJob.client_host, "(sem estação)") if by == "client" else local_day(db, PrintJob.printed_at)
    rows = db.execute(select(key, _jobs, _total_pages, _color_pages, _total_cost)
                      .where(*_in_period(start, end, user_id, where)).group_by(key)).all()
    acc: dict[str, list] = {}
    for k, jobs, pages, color, cost in rows:
        name = str(k)[:7] if by == "month" else str(k)
        a = acc.setdefault(name, [0, 0, 0, Decimal(0)])
        a[0] += jobs
        a[1] += int(pages)
        a[2] += int(color)
        a[3] += Decimal(cost)
    out = [{"id": None, "name": n, "detail": None, "jobs": a[0], "pages": a[1], "color_pages": a[2],
            "cost": a[3].quantize(Decimal("0.01"))} for n, a in acc.items()]
    out.sort(key=(lambda r: r["name"]) if by in ("day", "month") else (lambda r: -r["pages"]))
    return out[:limit] if limit else out


def grouped(db: Session, start: date, end: date, by: GroupBy, limit: int | None = None,
            user_id: int | None = None, where: tuple = ()) -> list[dict]:
    if by in ("client", "day", "month"):
        return _grouped_flat(db, start, end, by, limit, user_id, where)
    if by == "user":
        key = (User.id, User.username, User.display_name)
        stmt = select(*key, _jobs, _total_pages, _color_pages, _total_cost).join(User, PrintJob.user_id == User.id)
    elif by == "department":
        name = func.coalesce(Department.name, "Sem setor")
        key = (Department.id, name, Department.cost_center)
        stmt = select(*key, _jobs, _total_pages, _color_pages, _total_cost).outerjoin(
            Department, PrintJob.department_id == Department.id)
    elif by == "group":
        # Quem está em mais de um grupo conta em cada um deles
        key = (UserGroup.id, UserGroup.name, UserGroup.description)
        stmt = (select(*key, _jobs, _total_pages, _color_pages, _total_cost)
                .join(GroupMember, GroupMember.user_id == PrintJob.user_id)
                .join(UserGroup, UserGroup.id == GroupMember.group_id))
    elif by == "printer":
        key = (Printer.id, Printer.name, PrintServer.name)
        stmt = (select(*key, _jobs, _total_pages, _color_pages, _total_cost)
                .join(Printer, PrintJob.printer_id == Printer.id)
                .join(PrintServer, Printer.server_id == PrintServer.id))
    else:
        key = (PrintServer.id, PrintServer.name, PrintServer.description)
        stmt = select(*key, _jobs, _total_pages, _color_pages, _total_cost).join(
            PrintServer, PrintJob.server_id == PrintServer.id)
    stmt = stmt.where(*_in_period(start, end, user_id, where)).group_by(*key).order_by(_total_pages.desc())
    if limit:
        stmt = stmt.limit(limit)
    return [
        {"id": r[0], "name": r[1], "detail": r[2], "jobs": r[3], "pages": int(r[4]),
         "color_pages": int(r[5]), "cost": Decimal(r[6]).quantize(Decimal("0.01"))}
        for r in db.execute(stmt).all()
    ]


def servers_status(db: Session) -> list[dict]:
    now = datetime.now(UTC)
    out = []
    for s in db.scalars(select(PrintServer).where(PrintServer.name != "MANUAL").order_by(PrintServer.name)):
        seen = s.last_seen_at
        if seen is not None and seen.tzinfo is None:
            seen = seen.replace(tzinfo=UTC)
        online = bool(seen and now - seen < timedelta(minutes=10))
        out.append({"id": s.id, "name": s.name, "description": s.description, "active": s.active,
                    "agent_version": s.agent_version, "last_seen_at": seen, "online": online})
    return out


def quota_status(db: Session, day: date) -> dict:
    """Consumo do mês corrente versus cota (usuário e setor)."""
    start, end = month_bounds(day)
    warn = get_settings().quota_warning_pct
    period = _in_period(start, end)

    def status(used: int, quota: int | None) -> tuple[float | None, str]:
        if not quota:
            return None, "sem_cota"
        pct = round(100 * used / quota, 1)
        return pct, "excedida" if pct >= 100 else "alerta" if pct >= warn else "ok"

    user_rows = db.execute(
        select(User.id, User.username, User.display_name, User.department_id, User.monthly_page_quota,
               Department.monthly_page_quota, func.coalesce(func.sum(PrintJob.total_pages), 0))
        .outerjoin(Department, User.department_id == Department.id)
        .join(PrintJob, (PrintJob.user_id == User.id) & period[0] & period[1])
        .group_by(User.id, User.username, User.display_name, User.department_id, User.monthly_page_quota,
                  Department.monthly_page_quota)
    ).all()
    users = []
    for uid, username, display, dept_id, quota, _dept_quota, used in user_rows:
        pct, st = status(int(used), quota)
        users.append({"id": uid, "username": username, "display_name": display, "department_id": dept_id,
                      "quota": quota, "used": int(used), "pct": pct, "status": st})

    dept_rows = db.execute(
        select(Department.id, Department.name, Department.monthly_page_quota,
               func.coalesce(func.sum(PrintJob.total_pages), 0))
        .outerjoin(PrintJob, (PrintJob.department_id == Department.id) & period[0] & period[1])
        .group_by(Department.id, Department.name, Department.monthly_page_quota)
    ).all()
    departments = []
    for did, name, quota, used in dept_rows:
        pct, st = status(int(used), quota)
        departments.append({"id": did, "name": name, "quota": quota, "used": int(used), "pct": pct, "status": st})

    group_rows = db.execute(
        select(UserGroup.id, UserGroup.name, UserGroup.monthly_page_quota,
               func.coalesce(func.sum(PrintJob.total_pages), 0))
        .outerjoin(GroupMember, GroupMember.group_id == UserGroup.id)
        .outerjoin(PrintJob, (PrintJob.user_id == GroupMember.user_id) & period[0] & period[1])
        .group_by(UserGroup.id, UserGroup.name, UserGroup.monthly_page_quota)
    ).all()
    groups = []
    for gid, name, quota, used in group_rows:
        pct, st = status(int(used), quota)
        groups.append({"id": gid, "name": name, "quota": quota, "used": int(used), "pct": pct, "status": st})

    order = {"excedida": 0, "alerta": 1, "ok": 2, "sem_cota": 3}
    key = lambda x: (order[x["status"]], -(x["pct"] or 0), -x["used"])  # noqa: E731
    return {"month": start.isoformat()[:7], "users": sorted(users, key=key),
            "departments": sorted(departments, key=key), "groups": sorted(groups, key=key)}
