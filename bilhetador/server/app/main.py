"""Aplicação FastAPI: API + dashboard estático."""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.db import init_db
from app.routers import access, admin, agent, alerts, archive, auth, branding, control, groups, portal, reports, schedules, smtp, supplies, tickets, users, vendor_portal

STATIC = Path(__file__).parent / "static"
# Contêiner: /app/agent; repositório: bilhetador/agent
AGENT_DIR = next((p for p in (Path(__file__).parents[1] / "agent", Path(__file__).parents[2] / "agent") if p.is_dir()),
                 Path(__file__).parents[1] / "agent")
VERSION = "1.2.0"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger(__name__)


def _alert_job() -> None:
    from app.db import get_sessionmaker
    from app.services.alerts import run_alerts
    from app.services.schedules import run_due

    with get_sessionmaker()() as db:
        result = run_alerts(db)
    log.info("Verificação de alertas: %s", result)
    with get_sessionmaker()() as db:
        sent = run_due(db)
    if sent:
        log.info("Relatórios agendados enviados: %s", sent)
    from app.services.vendor_portal import sync_due
    with get_sessionmaker()() as db:
        synced = sync_due(db)
    if synced:
        log.info("Portal do fornecedor: %s", synced)


async def _alert_loop() -> None:
    """Acorda a cada minuto e roda a verificação quando passa o intervalo configurado (painel ou .env)."""
    from app.services import alert_config

    await asyncio.sleep(60)  # deixa a aplicação estabilizar antes da 1ª verificação
    last = None
    while True:
        try:
            interval = max(alert_config.current().interval_minutes, 1) * 60
            now = asyncio.get_running_loop().time()
            if last is None or now - last >= interval - 5:
                last = now
                await asyncio.to_thread(_alert_job)
        except Exception:  # noqa: BLE001 - o agendador nunca deve morrer
            log.exception("Falha na verificação de alertas")
        await asyncio.sleep(60)


def _maintenance_job() -> None:
    """Rodízio diário das cópias das impressões (apaga as mais antigas que o prazo)."""
    from app.db import get_sessionmaker
    from app.services import archive as archive_svc

    settings = get_settings()
    with get_sessionmaker()() as db:
        due = archive_svc.purge_due(db, settings)
        db.commit()
        if due:
            archive_svc.purge(db, settings)


async def _maintenance_loop() -> None:
    """Roda independente dos alertas: a limpeza não pode parar se os alertas estiverem desligados."""
    await asyncio.sleep(120)
    while True:
        try:
            await asyncio.to_thread(_maintenance_job)
        except Exception:  # noqa: BLE001 - o agendador nunca deve morrer
            log.exception("Falha no rodízio das cópias das impressões")
        await asyncio.sleep(15 * 60)


def _pdf_job() -> dict:
    from app.db import get_sessionmaker
    from app.services import archive as archive_svc

    with get_sessionmaker()() as db:
        return archive_svc.convert_pending(db, get_settings())


async def _pdf_loop() -> None:
    """Converte para PDF as cópias recém-chegadas, para visualizar no navegador."""
    await asyncio.sleep(30)
    while True:
        try:
            result = await asyncio.to_thread(_pdf_job)
            if result:
                log.info("Cópias convertidas para PDF: %s", result)
                continue  # ainda pode haver fila: segue sem esperar
        except Exception:  # noqa: BLE001 - o agendador nunca deve morrer
            log.exception("Falha na conversão das cópias para PDF")
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    settings = get_settings()
    tasks = [asyncio.create_task(_maintenance_loop())]
    if settings.pdf_convert_enabled:
        tasks.append(asyncio.create_task(_pdf_loop()))
    if settings.alerts_enabled:
        tasks.append(asyncio.create_task(_alert_loop()))
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(title="Bilhetador — Bilhetagem de Impressão", version=VERSION, lifespan=lifespan,
              docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; script-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith("/api/docs"):
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    elif not request.url.path.startswith("/agent"):
        # Painel e /static: o navegador sempre revalida (ETag), então
        # uma atualização do servidor aparece sem precisar de Ctrl+F5.
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


for r in (agent.router, archive.router, auth.router, reports.router, users.router, supplies.router, alerts.router, admin.router, access.router, groups.router, portal.router, schedules.router, control.router, branding.router, smtp.router, tickets.router, vendor_portal.router):
    app.include_router(r)


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict:
    return {"status": "ok", "version": VERSION}


app.mount("/static", StaticFiles(directory=STATIC), name="static")
# Scripts públicos (sem segredos): a chave do agente é informada na instalação
app.mount("/agent", StaticFiles(directory=AGENT_DIR, check_dir=False), name="agent")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
