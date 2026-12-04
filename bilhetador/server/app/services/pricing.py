"""Cálculo de custo por trabalho."""
from decimal import ROUND_HALF_UP, Decimal

from app.config import Settings
from app.models import Printer


def unit_cost(printer: Printer, color: bool | None, settings: Settings) -> Decimal:
    """Preço por página. Cor desconhecida é tarifada como PB (conservador)."""
    if color:
        return printer.cost_color if printer.cost_color is not None else settings.default_cost_color
    return printer.cost_mono if printer.cost_mono is not None else settings.default_cost_mono


def job_cost(printer: Printer, total_pages: int, color: bool | None, settings: Settings) -> Decimal:
    return (unit_cost(printer, color, settings) * total_pages).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
