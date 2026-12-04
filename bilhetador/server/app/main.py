"""Aplicação FastAPI: API + dashboard estático."""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.db import init_db
from app.routers import admin, agent, auth, reports

STATIC = Path(__file__).parent / "static"
# Contêiner: /app/agent; repositório: bilhetador/agent
AGENT_DIR = next((p for p in (Path(__file__).parents[1] / "agent", Path(__file__).parents[2] / "agent") if p.is_dir()),
                 Path(__file__).parents[1] / "agent")
VERSION = "1.0.0"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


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
    return response


for r in (agent.router, auth.router, reports.router, admin.router):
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
