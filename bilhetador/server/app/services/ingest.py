"""Ingestão idempotente dos trabalhos enviados pelos agentes."""
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import PrintJob, Printer, PrinterSupply, PrintServer, SupplyReading, User
from app.schemas import AgentJob, AgentPrinter
from app.services.pricing import job_cost

HIDDEN_DOCUMENT = "[oculto]"


def normalize_username(raw: str) -> str:
    """'DOMINIO\\joao.silva' ou 'joao.silva@dominio' -> 'joao.silva'."""
    name = raw.strip()
    if "\\" in name:
        name = name.split("\\", 1)[1]
    if "@" in name:
        name = name.split("@", 1)[0]
    return name.lower() or "desconhecido"


def _get_or_create_user(db: Session, username: str, cache: dict[str, User]) -> User:
    if username in cache:
        return cache[username]
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        user = User(username=username, source="auto")
        db.add(user)
        db.flush()
    cache[username] = user
    return user


def _get_or_create_printer(db: Session, server: PrintServer, name: str, cache: dict[str, Printer]) -> Printer:
    if name in cache:
        return cache[name]
    printer = db.scalar(select(Printer).where(Printer.server_id == server.id, Printer.name == name))
    if printer is None:
        printer = Printer(server_id=server.id, name=name)
        db.add(printer)
        db.flush()
    cache[name] = printer
    return printer


def ingest_jobs(db: Session, server: PrintServer, jobs: list[AgentJob], settings: Settings) -> tuple[int, int]:
    """Grava os trabalhos; retorna (aceitos, duplicados). Reenvios do agente são ignorados."""
    record_ids = [j.record_id for j in jobs]
    existing = set(
        db.scalars(
            select(PrintJob.event_record_id).where(
                PrintJob.server_id == server.id, PrintJob.event_record_id.in_(record_ids)
            )
        )
    )
    users: dict[str, User] = {}
    printers: dict[str, Printer] = {}
    accepted = 0
    seen: set[int] = set()
    for job in jobs:
        if job.record_id in existing or job.record_id in seen:
            continue
        seen.add(job.record_id)
        user = _get_or_create_user(db, normalize_username(job.user), users)
        printer = _get_or_create_printer(db, server, job.printer.strip(), printers)
        copies = max(job.copies or 1, 1)
        total = job.pages if settings.pages_include_copies else job.pages * copies
        printed_at = job.printed_at if job.printed_at.tzinfo else job.printed_at.replace(tzinfo=UTC)
        db.add(
            PrintJob(
                server_id=server.id,
                printer_id=printer.id,
                user_id=user.id,
                department_id=user.department_id,
                event_record_id=job.record_id,
                spool_job_id=job.job_id,
                document=(job.document or "")[:255] if settings.store_document_names else HIDDEN_DOCUMENT,
                client_host=(job.client or "")[:255] or None,
                port=(job.port or "")[:255] or None,
                size_bytes=job.size_bytes,
                pages=job.pages,
                copies=copies,
                total_pages=total,
                color=job.color,
                duplex=job.duplex,
                cost=job_cost(printer, total, job.color, settings),
                printed_at=printed_at.astimezone(UTC),
            )
        )
        accepted += 1
    server.last_seen_at = datetime.now(UTC)
    db.commit()
    return accepted, len(jobs) - accepted


def sync_inventory(db: Session, server: PrintServer, printers: list[AgentPrinter]) -> int:
    """Atualiza o inventário das impressoras do servidor. Preserva tarifas e ajustes manuais."""
    existing = {p.name: p for p in db.scalars(select(Printer).where(Printer.server_id == server.id))}
    now = datetime.now(UTC)
    for item in printers:
        name = item.name.strip()
        printer = existing.get(name)
        if printer is None:
            printer = Printer(server_id=server.id, name=name, is_color=bool(item.color_capable))
            db.add(printer)
            existing[name] = printer
        for field in ("driver", "port_name", "host_address", "share_name", "shared", "comment",
                      "color_capable", "duplex_default", "status"):
            setattr(printer, field, getattr(item, field))
        if item.location and not printer.location:
            printer.location = item.location
        printer.inventory_at = now
        if item.supplies is not None:
            _replace_supplies(db, printer, item.supplies, now)
    server.last_seen_at = now
    db.commit()
    return len(printers)


def _replace_supplies(db: Session, printer: Printer, supplies, now: datetime) -> None:
    db.flush()  # garante printer.id para impressoras novas
    current = {x.name: x for x in db.scalars(select(PrinterSupply).where(PrinterSupply.printer_id == printer.id))}
    last_reading = dict(db.execute(select(SupplyReading.name, func.max(SupplyReading.at))
                                   .where(SupplyReading.printer_id == printer.id).group_by(SupplyReading.name)).all())
    reported = set()
    for sup in supplies:
        name = sup.name.strip()[:255]
        reported.add(name)
        row = current.get(name)
        if row is None:
            row = PrinterSupply(printer_id=printer.id, name=name)
            db.add(row)
        changed = row.level_pct != sup.level_pct
        row.kind, row.color, row.level_pct, row.updated_at = sup.kind, sup.color, sup.level_pct, now
        if sup.level_pct is not None:
            last = last_reading.get(name)
            # guarda quando o nível muda ou a cada 6 h (série para tendência sem inflar o banco)
            if changed or last is None or now - (last if last.tzinfo else last.replace(tzinfo=UTC)) >= timedelta(hours=6):
                db.add(SupplyReading(printer_id=printer.id, name=name, level_pct=sup.level_pct, at=now))
    for name, row in current.items():
        if name not in reported:
            db.delete(row)
