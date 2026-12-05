"""Identidade institucional dos relatórios (nome, unidade, rodapé e logo)."""
import io
from dataclasses import dataclass


DEFAULT_ORG = "Unimed São Carlos"
DEFAULT_UNIT = "TI - Infraestrutura, Redes e Operações"
DEFAULT_FOOTER = "Documento interno - uso restrito"
MAX_LOGO_BYTES = 1_000_000
LOGO_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg"}


@dataclass
class Brand:
    org_name: str = DEFAULT_ORG
    unit_name: str = DEFAULT_UNIT
    footer_text: str = DEFAULT_FOOTER
    logo: bytes | None = None
    logo_mime: str | None = None


def load() -> Brand:
    """Lê a identidade do banco; em falha (ou sem cadastro) usa o padrão."""
    from sqlalchemy.exc import SQLAlchemyError

    from app.db import get_sessionmaker
    from app.models import Branding

    try:
        with get_sessionmaker()() as db:
            b = db.get(Branding, 1)
            if b is None:
                return Brand()
            return Brand(b.org_name or DEFAULT_ORG, b.unit_name or DEFAULT_UNIT, b.footer_text or "", b.logo, b.logo_mime)
    except SQLAlchemyError:
        return Brand()


def validate_logo(data: bytes) -> tuple[bytes, str]:
    """Aceita só PNG/JPEG reais (abre com Pillow), reduz para no máximo 600 px de largura."""
    from PIL import Image, UnidentifiedImageError

    if len(data) > MAX_LOGO_BYTES:
        raise ValueError("Logo acima de 1 MB")
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()
        img = Image.open(io.BytesIO(data))
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError("Arquivo não é uma imagem PNG ou JPEG válida") from exc
    if img.format not in LOGO_TYPES:
        raise ValueError("Use PNG ou JPEG")
    if img.width > 600:
        img = img.resize((600, round(img.height * 600 / img.width)))
    out = io.BytesIO()
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    img.save(out, format="PNG")   # regrava: remove metadados e qualquer conteúdo embutido
    return out.getvalue(), "image/png"


