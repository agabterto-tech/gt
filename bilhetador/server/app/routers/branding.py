"""Identidade dos relatórios: nome da instituição, unidade, rodapé e logo."""
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Branding
from app.security import Principal, audit, current_principal, require
from app.services import branding as svc

router = APIRouter(prefix="/api/v1/branding", tags=["identidade"])


class BrandingIn(BaseModel):
    org_name: str = Field(min_length=1, max_length=128)
    unit_name: str = Field(min_length=1, max_length=160)
    footer_text: str | None = Field(default=None, max_length=255)


def _row(db: Session) -> Branding:
    b = db.get(Branding, 1)
    if b is None:
        b = Branding(id=1, org_name=svc.DEFAULT_ORG, unit_name=svc.DEFAULT_UNIT, footer_text=svc.DEFAULT_FOOTER)
        db.add(b)
    return b


@router.get("")
def get_branding(_: Principal = Depends(current_principal)) -> dict:
    b = svc.load()
    return {"org_name": b.org_name, "unit_name": b.unit_name, "footer_text": b.footer_text, "has_logo": bool(b.logo)}


@router.put("")
def save_branding(body: BrandingIn, db: Session = Depends(get_db), who: Principal = Depends(require("gerir_acessos"))) -> dict:
    b = _row(db)
    b.org_name, b.unit_name = body.org_name.strip(), body.unit_name.strip()
    b.footer_text = (body.footer_text or "").strip() or None
    b.updated_by, b.updated_at = who.username, datetime.now(UTC)
    audit(db, who, "identidade_alterada", f"{b.org_name} / {b.unit_name}")
    db.commit()
    return get_branding(who)


@router.get("/logo")
def get_logo(_: Principal = Depends(current_principal)) -> Response:
    b = svc.load()
    if not b.logo:
        raise HTTPException(404, "Sem logo cadastrado")
    return Response(b.logo, media_type=b.logo_mime or "image/png", headers={"Cache-Control": "no-store"})


@router.post("/logo")
async def upload_logo(request: Request, db: Session = Depends(get_db),
                      who: Principal = Depends(require("gerir_acessos"))) -> dict:
    """Corpo da requisição = bytes da imagem (Content-Type image/png ou image/jpeg)."""
    if int(request.headers.get("content-length") or 0) > svc.MAX_LOGO_BYTES:
        raise HTTPException(413, "Logo acima de 1 MB")
    data = b""
    async for chunk in request.stream():
        data += chunk
        if len(data) > svc.MAX_LOGO_BYTES:
            raise HTTPException(413, "Logo acima de 1 MB")
    try:
        png, mime = svc.validate_logo(data)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    b = _row(db)
    b.logo, b.logo_mime = png, mime
    b.updated_by, b.updated_at = who.username, datetime.now(UTC)
    audit(db, who, "identidade_alterada", "logo dos relatórios atualizado")
    db.commit()
    return {"has_logo": True}


@router.delete("/logo", status_code=204)
def delete_logo(db: Session = Depends(get_db), who: Principal = Depends(require("gerir_acessos"))) -> Response:
    b = _row(db)
    b.logo = b.logo_mime = None
    audit(db, who, "identidade_alterada", "logo dos relatórios removido")
    db.commit()
    return Response(status_code=204)
