"""Servidor de e-mail (SMTP) configurado pelo painel, sem editar o .env."""
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import SmtpSettings
from app.security import Principal, audit, require
from app.services import smtp as svc
from app.services.mailer import send_mail

router = APIRouter(prefix="/api/v1/smtp", tags=["smtp"])

EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class SmtpIn(BaseModel):
    host: str = Field(min_length=3, max_length=255, pattern=r"^[A-Za-z0-9.\-]+$")
    port: int = Field(ge=1, le=65535)
    security: Literal["starttls", "ssl", "none"]
    username: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=512)  # vazio = mantém a salva
    from_addr: str = Field(min_length=3, max_length=255)
    from_name: str | None = Field(default=None, max_length=120)


class TestIn(BaseModel):
    to: str = Field(pattern=EMAIL, max_length=255)
    config: SmtpIn | None = None  # testar antes de salvar


def _out(row: SmtpSettings | None) -> dict:
    settings = get_settings()
    cfg = svc.effective(settings)
    return {
        "source": cfg.source if cfg else None,
        "host": row.host if row else (cfg.host if cfg else ""),
        "port": row.port if row else (cfg.port if cfg else 587),
        "security": row.security if row else (cfg.security if cfg else "starttls"),
        "username": row.username if row else (cfg.username if cfg else ""),
        "from_addr": row.from_addr if row else (cfg.from_addr if cfg else ""),
        "has_password": bool(row and row.password_enc) or bool(cfg and cfg.source == "env" and cfg.password),
        "password_unreadable": bool(row and row.password_enc and svc.decrypt(settings, row.password_enc) is None),
        "updated_by": row.updated_by if row else None,
        "updated_at": row.updated_at if row else None,
    }


def _from_header(body: SmtpIn) -> str:
    addr = body.from_addr.strip()
    if "<" in addr:
        return addr
    name = (body.from_name or "").replace('"', "").strip()
    return f'"{name}" <{addr}>' if name else addr


def _config_from(body: SmtpIn, row: SmtpSettings | None) -> svc.SmtpConfig:
    settings = get_settings()
    password = body.password if body.password else (svc.decrypt(settings, row.password_enc) if row else None)
    return svc.SmtpConfig(body.host.strip(), body.port, body.security, (body.username or "").strip() or None,
                          password, _from_header(body), "painel")


@router.get("")
def get_smtp(db: Session = Depends(get_db), _: Principal = Depends(require("gerir_acessos"))) -> dict:
    return _out(db.get(SmtpSettings, 1))


@router.put("")
def save_smtp(body: SmtpIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_acessos"))) -> dict:
    settings = get_settings()
    row = db.get(SmtpSettings, 1) or SmtpSettings(id=1)
    row.host, row.port, row.security = body.host.strip(), body.port, body.security
    row.username = (body.username or "").strip() or None
    if body.password:
        row.password_enc = svc.encrypt(settings, body.password)
    if not row.username:
        row.password_enc = None
    row.from_addr = _from_header(body)
    row.updated_by, row.updated_at = who.username, datetime.now(UTC)
    db.add(row)
    audit(db, who, "smtp_alterado", f"{row.host}:{row.port} ({row.security})")
    db.commit()
    return _out(row)


@router.delete("")
def delete_smtp(db: Session = Depends(get_db), who: Principal = Depends(require("gerir_acessos"))) -> dict:
    row = db.get(SmtpSettings, 1)
    if row is not None:
        db.delete(row)
        audit(db, who, "smtp_removido", row.host)
        db.commit()
    return _out(None)


@router.post("/test")
def test_smtp(body: TestIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_acessos"))) -> dict:
    row = db.get(SmtpSettings, 1)
    cfg = _config_from(body.config, row) if body.config else svc.effective(get_settings())
    if cfg is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Preencha os dados do servidor de e-mail.")
    html = ("<p>Este é um e-mail de teste do <b>Bilhetador</b>.</p>"
            f"<p>Servidor {cfg.host}:{cfg.port} ({cfg.security}). Se você recebeu, os alertas por e-mail vão funcionar.</p>")
    try:
        send_mail(get_settings(), body.to, "Bilhetador: teste do servidor de e-mail", html,
                  f"Teste do Bilhetador. Servidor {cfg.host}:{cfg.port} ({cfg.security}).", cfg=cfg)
    except Exception as exc:  # noqa: BLE001
        audit(db, who, "smtp_testado", f"falha para {body.to}: {type(exc).__name__}")
        db.commit()
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, svc.explain(exc)) from None
    audit(db, who, "smtp_testado", f"ok para {body.to}")
    db.commit()
    return {"ok": True, "to": body.to}
