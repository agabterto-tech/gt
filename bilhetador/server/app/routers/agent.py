"""Endpoints consumidos pelos agentes coletores dos servidores de impressão."""
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import PrintServer
from app.schemas import AgentBatch, AgentControlSync, AgentHeartbeat, AgentInventory, IngestResult
from app.security import get_agent_server
from app.services import archive, control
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


@router.get("/archive")
def archive_config(_: PrintServer = Depends(get_agent_server), db: Session = Depends(get_db)) -> dict:
    """Diz ao agente se deve guardar os trabalhos impressos para enviar a cópia."""
    cfg = archive.get_config(db)
    ok, reason = archive.accepting(cfg, get_settings())
    db.commit()
    return {"enabled": cfg.enabled, "accepting": ok, "reason": reason, "max_file_mb": cfg.max_file_mb}


@router.post("/archive")
async def archive_upload(
    request: Request,
    record_id: int = Query(ge=0),
    server: PrintServer = Depends(get_agent_server),
    db: Session = Depends(get_db),
):
    """Recebe o arquivo de spool de um trabalho já enviado (corpo binário, application/octet-stream).

    201 gravado, 200 já existia, 404 trabalho ainda não chegou, 409 cópias desligadas,
    413 arquivo grande demais, 507 pouco espaço no disco.
    """
    settings = get_settings()
    cfg = await run_in_threadpool(archive.get_config, db)
    limit = cfg.max_file_mb * archive.MB
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"Arquivo acima de {cfg.max_file_mb} MB")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:  # não confia só no Content-Length
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"Arquivo acima de {cfg.max_file_mb} MB")
        chunks.append(chunk)
    try:
        # Compressão e criptografia fora do laço de eventos
        result = await run_in_threadpool(archive.store, db, settings, server, record_id, b"".join(chunks))
    except archive.ArchiveError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return JSONResponse({"id": result.copy.id, "created": result.created},
                        status_code=status.HTTP_201_CREATED if result.created else status.HTTP_200_OK)
