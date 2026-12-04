"""Dashboard, extrato de trabalhos, relatórios agrupados e exportação CSV."""
import csv
import io
from collections.abc import Iterable
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Department, PrintJob, Printer, PrintServer, User
from app.schemas import JobOut, Page
from app.security import Principal, current_principal
from app.services import reports
from app.services.periods import local_range, today_local, tz

router = APIRouter(prefix="/api/v1", tags=["relatórios"])

MAX_RANGE_DAYS = 400


def period(start: date | None = None, end: date | None = None) -> tuple[date, date]:
    end = end or today_local()
    start = start or end.replace(day=1)
    if start > end:
        raise HTTPException(422, "Data inicial maior que a final")
    if (end - start).days > MAX_RANGE_DAYS:
        raise HTTPException(422, f"Período máximo de {MAX_RANGE_DAYS} dias")
    return start, end


def job_filter(user_id: int | None = None, printer_id: int | None = None, server_id: int | None = None,
               department_id: int | None = None, color: bool | None = None, duplex: bool | None = None,
               min_pages: int | None = Query(None, ge=0), max_pages: int | None = Query(None, ge=0),
               document: str | None = Query(None, max_length=100),
               client_host: str | None = Query(None, max_length=100)) -> tuple:
    return reports.job_conditions(user_id=user_id, printer_id=printer_id, server_id=server_id,
                                  department_id=department_id, color=color, duplex=duplex, min_pages=min_pages,
                                  max_pages=max_pages, document=document, client_host=client_host)


def _csv(filename: str, header: list[str], rows: Iterable[list]) -> StreamingResponse:
    def gen():
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";")  # ; abre direto no Excel pt-BR
        buf.write("﻿")
        writer.writerow(header)
        for row in rows:
            writer.writerow([_neutralize(v) for v in row])
            if buf.tell() > 64_000:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    return StreamingResponse(gen(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _neutralize(value):
    """Evita injeção de fórmulas em planilhas (CSV injection)."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return "" if value is None else value


def _money(v) -> str:
    return f"{v:.2f}".replace(".", ",")


@router.get("/dashboard")
def dashboard(p: tuple[date, date] = Depends(period), flt: tuple = Depends(job_filter), db: Session = Depends(get_db),
              _: Principal = Depends(current_principal)) -> dict:
    start, end = p
    span = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span - 1)
    return {
        "period": {"start": start, "end": end},
        "kpis": reports.kpis(db, start, end, where=flt),
        "previous": reports.kpis(db, prev_start, prev_end, where=flt),
        "daily": reports.daily(db, start, end, where=flt),
        "top_users": reports.grouped(db, start, end, "user", 10, where=flt),
        "top_departments": reports.grouped(db, start, end, "department", 10, where=flt),
        "top_printers": reports.grouped(db, start, end, "printer", 10, where=flt),
        "servers": reports.servers_status(db),
    }


@router.get("/reports/{by}")
def report(by: reports.GroupBy, fmt: str = Query("json", pattern="^(json|csv)$"),
           p: tuple[date, date] = Depends(period), flt: tuple = Depends(job_filter),
           db: Session = Depends(get_db), _: Principal = Depends(current_principal)):
    start, end = p
    rows = reports.grouped(db, start, end, by, where=flt)
    if fmt == "json":
        return {"period": {"start": start, "end": end}, "by": by, "rows": rows}
    labels = {"user": ["Usuário", "Nome"], "department": ["Setor", "Centro de custo"],
              "printer": ["Impressora", "Servidor"], "server": ["Servidor", "Descrição"]}[by]
    return _csv(f"relatorio-{by}-{start}-{end}.csv", [*labels, "Trabalhos", "Páginas", "Páginas cor", "Custo (R$)"],
                ([r["name"], r["detail"], r["jobs"], r["pages"], r["color_pages"], _money(r["cost"])] for r in rows))


def _jobs_query(start: date, end: date, q: str | None, flt: tuple = ()):
    lo, hi = local_range(start, end)
    stmt = (
        select(PrintJob, User.username, User.display_name, Department.name, Printer.name, PrintServer.name)
        .join(User, PrintJob.user_id == User.id)
        .join(Printer, PrintJob.printer_id == Printer.id)
        .join(PrintServer, PrintJob.server_id == PrintServer.id)
        .outerjoin(Department, PrintJob.department_id == Department.id)
        .where(PrintJob.printed_at >= lo, PrintJob.printed_at < hi, *flt)
    )
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(or_(func.lower(User.username).like(like), func.lower(User.display_name).like(like),
                              func.lower(Printer.name).like(like), func.lower(PrintJob.document).like(like)))
    return stmt


def _to_out(row) -> JobOut:
    job, username, display, dept, printer, server = row
    return JobOut(id=job.id, printed_at=job.printed_at, username=username, display_name=display, department=dept,
                  printer=printer, server=server, document=job.document, client_host=job.client_host,
                  pages=job.pages, copies=job.copies, total_pages=job.total_pages, color=job.color,
                  duplex=job.duplex, cost=job.cost)


@router.get("/jobs", response_model=Page[JobOut])
def list_jobs(p: tuple[date, date] = Depends(period), q: str | None = Query(None, max_length=100),
              flt: tuple = Depends(job_filter), sort: str = Query("recent", pattern="^(recent|oldest|pages|cost)$"),
              page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500),
              db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> Page[JobOut]:
    stmt = _jobs_query(*p, q, flt)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    order = {"recent": PrintJob.printed_at.desc(), "oldest": PrintJob.printed_at.asc(),
             "pages": PrintJob.total_pages.desc(), "cost": PrintJob.cost.desc()}[sort]
    rows = db.execute(stmt.order_by(order, PrintJob.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return Page[JobOut](items=[_to_out(r) for r in rows], total=total or 0, page=page, page_size=page_size)


@router.get("/jobs/export")
def export_jobs(p: tuple[date, date] = Depends(period), q: str | None = Query(None, max_length=100),
                flt: tuple = Depends(job_filter), db: Session = Depends(get_db),
                _: Principal = Depends(current_principal)) -> StreamingResponse:
    stmt = _jobs_query(*p, q, flt).order_by(PrintJob.printed_at)
    yesno = {True: "Sim", False: "Não", None: ""}
    zone = tz()

    def rows():
        for r in db.execute(stmt.execution_options(yield_per=2000)):
            j = _to_out(r)
            yield [j.printed_at.astimezone(zone).strftime("%d/%m/%Y %H:%M:%S"), j.username, j.display_name, j.department, j.server, j.printer,
                   j.document, j.client_host, j.pages, j.copies, j.total_pages, yesno[j.color], yesno[j.duplex],
                   _money(j.cost)]

    return _csv(f"extrato-impressoes-{p[0]}-{p[1]}.csv",
                ["Data/hora", "Usuário", "Nome", "Setor", "Servidor", "Impressora", "Documento", "Estação",
                 "Páginas", "Cópias", "Total páginas", "Colorido", "Duplex", "Custo (R$)"], rows())


@router.get("/quotas")
def quotas(month: date | None = None, db: Session = Depends(get_db),
           _: Principal = Depends(current_principal)) -> dict:
    return reports.quota_status(db, month or today_local())
