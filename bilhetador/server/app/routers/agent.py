"""Endpoints consumidos pelos agentes coletores dos servidores de impressão."""
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import PrintServer
from app.schemas import AgentBatch, AgentControlSync, AgentHeartbeat, AgentInventory, IngestResult
from app.security import get_agent_server
from app.services import control
from app.services.ingest import ingest_jobs, sync_inventory

router = APIRouter(prefix="/api/v1/agent", tags=["agente"])


@router.post("/jobs", response_model=IngestResult)
def post_jobs(
    batch: AgentBatch,
    server: PrintServer = Depends(get_agent_server),
    db: Session = Depends(get_db),
) -> IngestResult:
    settings = get_settings()
    if len(batch.jobs) > settings.max_batch_size:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"Lote acima de {settings.max_batch_size} trabalhos")
    if batch.agent_version:
        server.agent_version = batch.agent_version
    accepted, duplicates = ingest_jobs(db, server, batch.jobs, settings)
    return IngestResult(accepted=accepted, duplicates=duplicates)


@router.post("/heartbeat", status_code=status.HTTP_204_NO_CONTENT)
def heartbeat(
    body: AgentHeartbeat,
    server: PrintServer = Depends(get_agent_server),
    db: Session = Depends(get_db),
) -> None:
    server.last_seen_at = datetime.now(UTC)
    if body.agent_version:
        server.agent_version = body.agent_version
    db.commit()


@router.post("/printers")
def post_printers(
    body: AgentInventory,
    server: PrintServer = Depends(get_agent_server),
    db: Session = Depends(get_db),
) -> dict:
    if body.agent_version:
        server.agent_version = body.agent_version
    return {"printers": sync_inventory(db, server, body.printers)}


@router.get("/control")
def control_config(server: PrintServer = Depends(get_agent_server), db: Session = Depends(get_db)) -> dict:
    """Filas deste servidor com controle ligado (o agente de controle só mexe nelas)."""
    return control.agent_config(db, server, get_settings())


@router.post("/control/sync")
def control_sync(body: AgentControlSync, server: PrintServer = Depends(get_agent_server),
                 db: Session = Depends(get_db)) -> dict:
    return control.sync(db, server, body, get_settings())
