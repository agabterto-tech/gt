"""Lançamentos manuais: impressoras sem agente (copiadoras) e impressões avulsas."""
import secrets
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import PrintJob, Printer, PrintServer, User
from app.security import hash_api_key
from app.services.pricing import job_cost

MANUAL_SERVER = "MANUAL"


def manual_server(db: Session) -> PrintServer:
    """Servidor fictício que agrupa o que não vem de agente. Inativo: nenhuma chave de agente vale para ele."""
    srv = db.scalar(select(PrintServer).where(PrintServer.name == MANUAL_SERVER))
    if srv is None:
        srv = PrintServer(name=MANUAL_SERVER, description="Lançamentos manuais", active=False,
                          api_key_hash=hash_api_key("manual-" + secrets.token_urlsafe(32)))
        db.add(srv)
        db.flush()
    return srv


def add_job(db: Session, settings: Settings, user: User, printer: Printer, *, pages: int, copies: int, color: bool,
            duplex: bool | None, document: str | None, printed_at: datetime | None) -> PrintJob:
    srv = manual_server(db)
    # Ids negativos não colidem com os RecordId reais do log do Windows
    next_id = (db.scalar(select(func.min(PrintJob.event_record_id)).where(PrintJob.server_id == srv.id)) or 0)
    total = pages * copies
    job = PrintJob(server_id=srv.id, printer_id=printer.id, user_id=user.id, department_id=user.department_id,
                   event_record_id=min(next_id, 0) - 1, document=(document or "").strip() or None,
                   client_host="lançamento manual", pages=pages, copies=copies, total_pages=total, color=color,
                   duplex=duplex, cost=job_cost(printer, total, color, settings),
                   printed_at=printed_at or datetime.now(UTC))
    db.add(job)
    return job
