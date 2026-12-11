"""Cópias das impressões: configuração do rodízio, indicador de espaço, consulta e download auditado."""
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import ArchivedCopy, Printer, PrintJob, User
from app.security import Principal, audit, current_principal, require
from app.services import archive as svc

router = APIRouter(prefix="/api/v1/archive", tags=["cópias das impressões"])


class ArchiveSettingsIn(BaseModel):
    enabled: bool
    retention_days: int = Field(ge=1, le=3650)
    max_file_mb: int = Field(ge=1, le=500)
    min_free_gb: int = Field(ge=0, le=100000)
    lgpd_ack: bool = False  # confirmação de que os colaboradores foram informados (exigida ao ligar)


def _settings_out(db: Session) -> dict:
    cfg = svc.get_config(db)
    return {"enabled": cfg.enabled, "retention_days": cfg.retention_days, "max_file_mb": cfg.max_file_mb,
            "min_free_gb": cfg.min_free_gb, "updated_by": cfg.updated_by, "updated_at": cfg.updated_at,
            "usage": svc.usage(db, get_settings())}


def _can_see(who: Principal) -> Principal:
    if not (who.can("ver_copias") or who.can("gerir_acessos")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sem permissão: " + "Ver e baixar cópias das impressões")
    return who


@router.get("/settings")
def get_archive_settings(db: Session = Depends(get_db), who: Principal = Depends(current_principal)) -> dict:
    _can_see(who)
    out = _settings_out(db)
    db.commit()
    return out


@router.put("/settings")
def put_archive_settings(body: ArchiveSettingsIn, db: Session = Depends(get_db),
                         who: Principal = Depends(require("gerir_acessos"))) -> dict:
    cfg = svc.get_config(db)
    if body.enabled and not cfg.enabled and not body.lgpd_ack:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "Confirme que os colaboradores foram informados antes de ligar as cópias (LGPD)")
    before = (cfg.enabled, cfg.retention_days, cfg.max_file_mb, cfg.min_free_gb)
    cfg.enabled, cfg.retention_days = body.enabled, body.retention_days
    cfg.max_file_mb, cfg.min_free_gb = body.max_file_mb, body.min_free_gb
    cfg.updated_by, cfg.updated_at = who.username, datetime.now(UTC)
    audit(db, who, "copias_config",
          f"ligado={before[0]}->{body.enabled} prazo={before[1]}->{body.retention_days} dias "
          f"max={before[2]}->{body.max_file_mb} MB livre_min={before[3]}->{body.min_free_gb} GB")
    db.commit()
    return _settings_out(db)


@router.post("/purge")
def purge_now(db: Session = Depends(get_db), who: Principal = Depends(require("gerir_acessos"))) -> dict:
    result = svc.purge(db, get_settings())
    audit(db, who, "copias_limpeza_manual", f"{result.get('deleted', 0)} cópias, {result.get('freed_bytes', 0)} bytes")
    db.commit()
    return result


def _day_bounds(start: date | None, end: date | None) -> tuple[datetime | None, datetime | None]:
    tz = ZoneInfo(get_settings().timezone)
    lo = datetime.combine(start, time.min, tz).astimezone(UTC) if start else None
    hi = datetime.combine(end + timedelta(days=1), time.min, tz).astimezone(UTC) if end else None
    return lo, hi


@router.get("")
def list_copies(
    q: str | None = Query(default=None, max_length=120),
    start: date | None = None,
    end: date | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    who: Principal = Depends(require("ver_copias")),
) -> dict:
    cfg = svc.get_config(db)
    show_doc = who.can("ver_documentos")
    stmt = (select(ArchivedCopy, PrintJob, User.username, User.display_name, Printer.name)
            .join(PrintJob, ArchivedCopy.job_id == PrintJob.id).join(User, PrintJob.user_id == User.id)
            .join(Printer, PrintJob.printer_id == Printer.id))
    if who.departments:
        stmt = stmt.where(PrintJob.department_id.in_(who.departments))
    lo, hi = _day_bounds(start, end)
    if lo:
        stmt = stmt.where(PrintJob.printed_at >= lo)
    if hi:
        stmt = stmt.where(PrintJob.printed_at < hi)
    if q:
        like = f"%{q.strip().lower()}%"
        conds = [func.lower(User.username).like(like), func.lower(func.coalesce(User.display_name, "")).like(like),
                 func.lower(Printer.name).like(like)]
        if show_doc:
            conds.append(func.lower(func.coalesce(PrintJob.document, "")).like(like))
        stmt = stmt.where(or_(*conds))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(PrintJob.printed_at.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    items = [{
        "id": c.id, "job_id": j.id, "printed_at": j.printed_at, "username": username, "display_name": display,
        "document": j.document if show_doc else None, "printer": printer, "pages": j.total_pages,
        "format": c.file_format, "format_label": svc.FORMAT_LABEL.get(c.file_format, c.file_format),
        "size_bytes": c.size_bytes, "stored_at": c.stored_at, "expires_at": svc.expires_at(c, cfg),
        "downloads": c.download_count, "views": c.view_count,
        "pdf": c.pdf_status == "ok", "pdf_status": c.pdf_status or "fila", "pdf_error": c.pdf_error,
    } for c, j, username, display, printer in rows]
    db.commit()
    return {"total": total, "page": page, "page_size": page_size, "items": items}


def _load(db: Session, copy_id: int, who: Principal):
    row = db.execute(select(ArchivedCopy, PrintJob, User.username)
                     .join(PrintJob, ArchivedCopy.job_id == PrintJob.id).join(User, PrintJob.user_id == User.id)
                     .where(ArchivedCopy.id == copy_id)).first()
    if row is None or (who.departments and row[1].department_id not in who.departments):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cópia não encontrada ou já apagada pelo rodízio")
    return row


def _read(fn, copy: ArchivedCopy) -> bytes:
    try:
        return fn(get_settings(), copy)
    except FileNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Arquivo não está mais no disco ou ainda não foi convertido") from None
    except PermissionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


def _who_what(copy: ArchivedCopy, job: PrintJob, username: str) -> str:
    return f"cópia {copy.id} do trabalho {job.id} de {username} ({job.printed_at:%d/%m/%Y %H:%M} UTC)"


@router.get("/{copy_id}/view")
def view_copy(copy_id: int, db: Session = Depends(get_db), who: Principal = Depends(require("ver_copias"))):
    """PDF para ver no navegador, dentro do painel. Cada abertura vai para a auditoria."""
    copy, job, username = _load(db, copy_id, who)
    data = _read(svc.read_pdf, copy)
    copy.view_count += 1
    audit(db, who, "copia_visualizada", _who_what(copy, job, username))
    db.commit()
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="impressao-{job.id}.pdf"',
        "Cache-Control": "no-store",
        # Pode abrir num quadro do próprio painel, nunca em outro site
        "X-Frame-Options": "SAMEORIGIN",
        "Content-Security-Policy": "frame-ancestors 'self'",
    })


@router.get("/{copy_id}/download")
def download_copy(copy_id: int, formato: str = Query(default="original", pattern="^(original|pdf)$"),
                  db: Session = Depends(get_db), who: Principal = Depends(require("ver_copias"))):
    copy, job, username = _load(db, copy_id, who)
    if formato == "pdf":
        data, ext = _read(svc.read_pdf, copy), "pdf"
    else:
        data, ext = _read(svc.read, copy), svc.EXTENSIONS.get(copy.file_format, "prn")
    copy.download_count += 1
    audit(db, who, "copia_baixada", f"{_who_what(copy, job, username)} em {ext.upper()}")
    db.commit()
    return Response(data, media_type="application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="impressao-{job.id}.{ext}"',
        "Cache-Control": "no-store",
    })
