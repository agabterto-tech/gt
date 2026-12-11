"""Dashboard, extrato de trabalhos, relatórios agrupados e exportação CSV."""
import csv
import io
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.config import get_settings
from app.models import ArchivedCopy, Department, PrintJob, Printer, PrintServer, User, UserGroup
from app.schemas import JobOut, ManualJobIn, Page
from app.security import Principal, audit, current_principal, require
from app.services import archive, manual, reports
from app.services.exporter import Col, export
from app.services.ingest import normalize_username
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
               client_host: str | None = Query(None, max_length=100), group_id: int | None = None,
               who: Principal = Depends(require("ver_relatorios"))) -> tuple:
    scope = (PrintJob.department_id.in_(who.departments),) if who.departments else ()
    return scope + reports.job_conditions(user_id=user_id, printer_id=printer_id, server_id=server_id,
                                  department_id=department_id, color=color, duplex=duplex, min_pages=min_pages,
                                  max_pages=max_pages, document=document, client_host=client_host, group_id=group_id)


FILTER_LABELS = {"q": "Busca", "department_id": "Setor", "server_id": "Servidor", "printer_id": "Impressora",
                 "user_id": "Usuário", "color": "Cor", "duplex": "Frente e verso", "min_pages": "Mín. de páginas",
                 "max_pages": "Máx. de páginas", "document": "Documento contém", "client_host": "Estação",
                 "group_id": "Grupo"}


def describe_filters(db: Session, request: Request, p: tuple[date, date] | None = None,
                     who: Principal | None = None) -> dict[str, str]:
    """Texto legível dos filtros aplicados, impresso no cabeçalho do PDF/Excel."""
    out: dict[str, str] = {}
    if p:
        out["Período"] = f"{p[0]:%d/%m/%Y} a {p[1]:%d/%m/%Y}"
    models = {"department_id": Department, "server_id": PrintServer, "printer_id": Printer, "user_id": User,
              "group_id": UserGroup}
    for key, label in FILTER_LABELS.items():
        val = request.query_params.get(key)
        if not val:
            continue
        if key in models and val.isdigit():
            obj = db.get(models[key], int(val))
            val = getattr(obj, "name", None) or getattr(obj, "username", None) or val
        elif key in ("color", "duplex"):
            val = {"true": "Sim", "false": "Não"}.get(val, val)
        out[label] = str(val)
    if who and who.departments:
        names = db.scalars(select(Department.name).where(Department.id.in_(who.departments))).all()
        out["Escopo do usuário"] = ", ".join(names)
    return out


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


@router.get("/analytics")
def analytics(p: tuple[date, date] = Depends(period), flt: tuple = Depends(job_filter), db: Session = Depends(get_db),
              _: Principal = Depends(current_principal)) -> dict:
    """Gráficos comparativos dos relatórios (somente leitura, mesmos filtros e escopo do painel)."""
    return reports.analytics(db, *p, where=flt)


REPORT_META = {
    "user": ("Consumo por usuário", ["Usuário", "Nome"]),
    "department": ("Consumo por setor / centro de custo", ["Setor", "Centro de custo"]),
    "printer": ("Consumo por impressora", ["Impressora", "Servidor"]),
    "server": ("Consumo por servidor", ["Servidor", "Descrição"]),
    "client": ("Consumo por estação", ["Estação", None]),
    "group": ("Consumo por grupo", ["Grupo", "Descrição"]),
    "day": ("Consumo por dia", ["Dia", None]),
    "month": ("Consumo por mês", ["Mês", None]),
}


@router.get("/reports/{by}")
def report(by: reports.GroupBy, request: Request, fmt: str = Query("json", pattern="^(json|csv|xlsx|pdf)$"),
           p: tuple[date, date] = Depends(period), flt: tuple = Depends(job_filter),
           db: Session = Depends(get_db), who: Principal = Depends(current_principal)):
    start, end = p
    rows = reports.grouped(db, start, end, by, where=flt)
    if fmt == "json":
        return {"period": {"start": start, "end": end}, "by": by, "rows": rows}
    title, labels = REPORT_META[by]
    cols = [Col(labels[0], width=2)] + ([Col(labels[1], width=1.6)] if labels[1] else [])
    cols += [Col("Trabalhos", "int"), Col("Páginas", "int"), Col("Páginas cor", "int"), Col("% cor", "pct"),
             Col("Custo", "money")]
    tot = [sum(r["jobs"] for r in rows), sum(r["pages"] for r in rows), sum(r["color_pages"] for r in rows),
           sum((r["cost"] for r in rows), Decimal(0))]

    def data():
        for r in rows:
            pct = 100 * r["color_pages"] / r["pages"] if r["pages"] else 0
            yield [r["name"]] + ([r["detail"]] if labels[1] else []) + [r["jobs"], r["pages"], r["color_pages"], pct, r["cost"]]

    summary = [("Total de trabalhos", f"{tot[0]:,}".replace(",", ".")), ("Total de páginas", f"{tot[1]:,}".replace(",", ".")),
               ("Custo total", f"R$ {tot[3]:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."))]
    return export(fmt, filename=f"relatorio-{by}-{start}-{end}", title=title, cols=cols, rows=data(),
                  filters=describe_filters(db, request, p, who), author=who.username, summary=summary)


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


def _to_out(row, docs: bool = True) -> JobOut:
    job, username, display, dept, printer, server = row
    return JobOut(id=job.id, printed_at=job.printed_at, username=username, display_name=display, department=dept,
                  user_id=job.user_id, printer_id=job.printer_id,
                  printer=printer, server=server, document=job.document if docs else None, client_host=job.client_host,
                  pages=job.pages, copies=job.copies, total_pages=job.total_pages, color=job.color,
                  duplex=job.duplex, cost=job.cost)


@router.get("/jobs", response_model=Page[JobOut])
def list_jobs(p: tuple[date, date] = Depends(period), q: str | None = Query(None, max_length=100),
              flt: tuple = Depends(job_filter), sort: str = Query("recent", pattern="^(recent|oldest|pages|cost)$"),
              page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500),
              db: Session = Depends(get_db), who: Principal = Depends(current_principal)) -> Page[JobOut]:
    stmt = _jobs_query(*p, q, flt)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    order = {"recent": PrintJob.printed_at.desc(), "oldest": PrintJob.printed_at.asc(),
             "pages": PrintJob.total_pages.desc(), "cost": PrintJob.cost.desc()}[sort]
    rows = db.execute(stmt.order_by(order, PrintJob.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return Page[JobOut](items=[_to_out(r, who.can("ver_documentos")) for r in rows], total=total or 0, page=page, page_size=page_size)


@router.get("/jobs/export")
def export_jobs(request: Request, p: tuple[date, date] = Depends(period), q: str | None = Query(None, max_length=100),
                fmt: str = Query("csv", pattern="^(csv|xlsx|pdf)$"),
                flt: tuple = Depends(job_filter), db: Session = Depends(get_db),
                who: Principal = Depends(current_principal)):
    docs = who.can("ver_documentos")
    stmt = _jobs_query(*p, q, flt).order_by(PrintJob.printed_at)
    yesno = {True: "Sim", False: "Não", None: ""}

    def rows():
        for r in db.execute(stmt.execution_options(yield_per=2000)):
            j = _to_out(r, docs)
            if fmt == "pdf":
                yield [j.printed_at, j.username, j.department, j.printer, j.document, j.client_host,
                       j.total_pages, yesno[j.color], j.cost]
            else:
                yield [j.printed_at, j.username, j.display_name, j.department, j.server, j.printer, j.document,
                       j.client_host, j.pages, j.copies, j.total_pages, yesno[j.color], yesno[j.duplex], j.cost]

    if fmt == "pdf":
        cols = [Col("Data/hora", "datetime", 1.5), Col("Usuário", width=1.3), Col("Setor", width=1.3),
                Col("Impressora", width=1.3), Col("Documento", width=2.4), Col("Estação"), Col("Págs.", "int", 0.6),
                Col("Cor", width=0.5), Col("Custo", "money", 0.9)]
    else:
        cols = [Col("Data/hora", "datetime"), Col("Usuário"), Col("Nome"), Col("Setor"), Col("Servidor"),
                Col("Impressora"), Col("Documento"), Col("Estação"), Col("Páginas", "int"), Col("Cópias", "int"),
                Col("Total páginas", "int"), Col("Colorido"), Col("Duplex"), Col("Custo", "money")]
    return export(fmt, filename=f"extrato-impressoes-{p[0]}-{p[1]}", title="Extrato de impressões", cols=cols,
                  rows=rows(), filters=describe_filters(db, request, p, who), author=who.username)


@router.get("/quotas")
def quotas(month: date | None = None, db: Session = Depends(get_db),
           who: Principal = Depends(require("ver_relatorios"))) -> dict:
    data = reports.quota_status(db, month or today_local())
    if who.departments:
        data["users"] = [u for u in data["users"] if u["department_id"] in who.departments]
        data["departments"] = [d for d in data["departments"] if d["id"] in who.departments]
        data["groups"] = []
    return data


STARTED_AT = datetime.now(UTC)


@router.get("/status")
def system_status(db: Session = Depends(get_db), who: Principal = Depends(require("ver_relatorios"))) -> dict:
    """Visão ao vivo no estilo do painel do PaperCut: estado do sistema, impacto ambiental, 30 dias e atividade."""
    from app.services import alerts as alert_svc

    settings = get_settings()
    today = today_local()
    scope = (PrintJob.department_id.in_(who.departments),) if who.departments else ()
    lo, hi = local_range(today, today)
    today_cond = (PrintJob.printed_at >= lo, PrintJob.printed_at < hi, *scope)
    pages_today, jobs_today, clients_today = db.execute(
        select(func.coalesce(func.sum(PrintJob.total_pages), 0), func.count(PrintJob.id),
               func.count(func.distinct(PrintJob.client_host))).where(*today_cond)).one()
    total_pages, first_job = db.execute(
        select(func.coalesce(func.sum(PrintJob.total_pages), 0), func.min(PrintJob.printed_at)).where(*scope)).one()
    duplex_pages = db.scalar(select(func.coalesce(func.sum(PrintJob.total_pages), 0))
                             .where(PrintJob.duplex.is_(True), *scope)) or 0
    sheets = int(total_pages) - int(duplex_pages) // 2   # frente e verso economiza meia folha por página
    per_printer = dict(db.execute(select(PrintJob.printer_id, func.sum(PrintJob.total_pages))
                                  .where(*today_cond).group_by(PrintJob.printer_id)).all())
    printers = db.execute(select(Printer, PrintServer.name).join(PrintServer, PrintServer.id == Printer.server_id)
                          .where(Printer.active.is_(True)).order_by(Printer.name)).all()
    found = alert_svc.evaluate(db, settings)
    recent = db.execute(_jobs_query(today - timedelta(days=1), today, None, tuple(scope))
                        .order_by(PrintJob.printed_at.desc()).limit(12)).all()
    servers = reports.servers_status(db)
    users_count = db.scalar(select(func.count()).select_from(User).where(
        User.active.is_(True), *((User.department_id.in_(who.departments),) if who.departments else ()))) or 0
    up = datetime.now(UTC) - STARTED_AT
    return {
        "status": {
            "uptime_seconds": int(up.total_seconds()), "users": users_count, "printers": len(printers),
            "servers": len(servers), "servers_online": sum(s["online"] for s in servers),
            "errors": sum(a.severity == "critico" for a in found), "warnings": sum(a.severity == "atencao" for a in found),
            "total_pages": int(total_pages), "pages_today": int(pages_today), "jobs_today": jobs_today,
            "active_clients_today": clients_today,
        },
        "environment": {
            "since": first_job, "sheets": sheets,
            "trees": round(sheets / settings.eco_sheets_per_tree, 2),
            "co2_kg": round(sheets * settings.eco_co2_g_per_sheet / 1000, 1),
            "bulb_hours": round(sheets * settings.eco_wh_per_sheet / 60, 0),
            "factors": {"sheets_per_tree": settings.eco_sheets_per_tree, "co2_g_per_sheet": settings.eco_co2_g_per_sheet,
                        "wh_per_sheet": settings.eco_wh_per_sheet},
        },
        "last30": reports.daily(db, today - timedelta(days=29), today, where=scope),
        "printers": [{"id": p.id, "name": p.name, "server": sn, "location": p.location, "status": p.status,
                      "pages_today": int(per_printer.get(p.id, 0))} for p, sn in printers],
        "activity": [_to_out(r, who.can("ver_documentos")).model_dump() for r in recent],
    }


@router.get("/quotas/export")
def export_quotas(fmt: str = Query("xlsx", pattern="^(csv|xlsx|pdf)$"), db: Session = Depends(get_db),
                  who: Principal = Depends(require("ver_relatorios"))):
    data = quotas(None, db, who)
    labels = {"ok": "Dentro", "alerta": "Atenção", "excedida": "Excedida", "sem_cota": "Sem cota"}
    rows = [["Setor", d["name"], None, d["quota"], d["used"], d["pct"], labels[d["status"]]] for d in data["departments"]]
    rows += [["Grupo", g["name"], None, g["quota"], g["used"], g["pct"], labels[g["status"]]] for g in data["groups"]]
    rows += [["Usuário", u["display_name"] or u["username"], u["username"], u["quota"], u["used"], u["pct"],
              labels[u["status"]]] for u in data["users"]]
    cols = [Col("Tipo", width=0.7), Col("Nome", width=2), Col("Login", width=1.2), Col("Cota", "int"),
            Col("Usado", "int"), Col("% da cota", "pct"), Col("Situação")]
    return export(fmt, filename=f"cotas-{data['month']}", title=f"Cotas do mês {data['month']}", cols=cols, rows=rows,
                  author=who.username)


@router.get("/jobs/{job_id}")
def job_detail(job_id: int, db: Session = Depends(get_db), who: Principal = Depends(require("ver_relatorios"))) -> dict:
    row = db.execute(
        select(PrintJob, User.username, User.display_name, Department.name, Printer.name, PrintServer.name)
        .join(User, PrintJob.user_id == User.id).join(Printer, PrintJob.printer_id == Printer.id)
        .join(PrintServer, PrintJob.server_id == PrintServer.id)
        .outerjoin(Department, PrintJob.department_id == Department.id).where(PrintJob.id == job_id)).first()
    if row is None or (who.departments and row[0].department_id not in who.departments):
        raise HTTPException(404, "Impressão não encontrada")
    job = row[0]
    printer = db.get(Printer, job.printer_id)
    copy = db.scalar(select(ArchivedCopy).where(ArchivedCopy.job_id == job.id))
    archived = None
    if copy is not None and who.can("ver_copias"):
        archived = {"id": copy.id, "format": copy.file_format, "format_label": archive.FORMAT_LABEL.get(copy.file_format),
                    "size_bytes": copy.size_bytes, "expires_at": archive.expires_at(copy, archive.get_config(db)),
                    "pdf": copy.pdf_status == "ok", "pdf_status": copy.pdf_status or "fila"}
    return {**_to_out(row, who.can("ver_documentos")).model_dump(), "archive": archived, "server_id": job.server_id,
            "department_id": job.department_id, "spool_job_id": job.spool_job_id, "event_record_id": job.event_record_id,
            "port": job.port, "size_bytes": job.size_bytes, "ingested_at": job.ingested_at,
            "manual": job.event_record_id < 0, "printer_location": printer.location if printer else None,
            "unit_cost": (job.cost / job.total_pages) if job.total_pages else None}


@router.post("/jobs/manual", status_code=201)
def manual_job(body: ManualJobIn, db: Session = Depends(get_db), who: Principal = Depends(require("lancar_impressoes"))) -> dict:
    user = db.scalar(select(User).where(User.username == normalize_username(body.username)))
    if user is None:
        raise HTTPException(422, "Usuário não encontrado. Cadastre-o em Usuários antes do lançamento.")
    if who.departments and user.department_id not in who.departments:
        raise HTTPException(403, "Usuário fora do seu escopo de setores")
    printer = db.get(Printer, body.printer_id)
    if printer is None:
        raise HTTPException(422, "Impressora inexistente")
    job = manual.add_job(db, get_settings(), user, printer, pages=body.pages, copies=body.copies, color=body.color,
                         duplex=body.duplex, document=body.document, printed_at=body.printed_at)
    db.flush()
    audit(db, who, "impressao_manual", f"{user.username} {printer.name} {job.total_pages} pág. R$ {job.cost:.2f}")
    db.commit()
    return {"id": job.id, "total_pages": job.total_pages, "cost": job.cost}
