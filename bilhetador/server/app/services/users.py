"""Regras de negócio de usuários: saldo, resumo, criação e importação CSV."""
import csv
import io
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import BalanceTransaction, Department, PrintJob, User
from app.services.ingest import normalize_username

ZERO = Decimal("0")


def balances(db: Session, users: list[User]) -> dict[int, Decimal | None]:
    """Saldo por usuário. None = usuário sem créditos lançados (controle de saldo desativado)."""
    ids = [u.id for u in users]
    if not ids:
        return {}
    credits = dict(db.execute(
        select(BalanceTransaction.user_id, func.sum(BalanceTransaction.amount))
        .where(BalanceTransaction.user_id.in_(ids)).group_by(BalanceTransaction.user_id)).all())
    spent = dict(db.execute(
        select(PrintJob.user_id, func.sum(PrintJob.cost))
        .join(User, User.id == PrintJob.user_id)
        .where(PrintJob.user_id.in_(ids), User.balance_since.is_not(None), PrintJob.printed_at >= User.balance_since)
        .group_by(PrintJob.user_id)).all())
    out: dict[int, Decimal | None] = {}
    for u in users:
        out[u.id] = None if u.id not in credits else (
            Decimal(credits[u.id]) - Decimal(spent.get(u.id) or 0)).quantize(Decimal("0.01"))
    return out


def add_credit(db: Session, user: User, amount: Decimal, comment: str | None, actor: str) -> None:
    if user.balance_since is None:
        user.balance_since = datetime.now(UTC)  # só impressões a partir do 1º crédito debitam o saldo
    db.add(BalanceTransaction(user_id=user.id, amount=amount, comment=(comment or None), actor=actor))


def clean(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def resolve_department(db: Session, name: str | None, cost_center: str | None = None) -> Department | None:
    name = clean(name)
    if not name:
        return None
    dept = db.scalar(select(Department).where(func.lower(Department.name) == name.lower()))
    if dept is None:
        dept = Department(name=name, cost_center=clean(cost_center))
        db.add(dept)
        db.flush()
    return dept


# Aceita cabeçalhos em português ou inglês
_ALIASES = {
    "username": {"username", "usuario", "usuário", "login", "samaccountname"},
    "display_name": {"nome", "name", "display_name", "nome completo"},
    "email": {"email", "e-mail", "mail"},
    "department": {"setor", "department", "departamento"},
    "cost_center": {"centro_custo", "centro de custo", "cost_center", "cc"},
    "quota": {"cota", "quota", "cota mensal", "monthly_page_quota"},
    "id_number": {"matricula", "matrícula", "id", "cartao", "cartão", "id_number"},
    "credit": {"credito", "crédito", "saldo", "credit", "balance"},
}


def _column_map(header: list[str]) -> dict[str, int]:
    norm = [h.strip().lower().lstrip("﻿") for h in header]
    return {key: norm.index(alias) for key, aliases in _ALIASES.items()
            for alias in aliases if alias in norm}


def import_csv(db: Session, text: str, update_existing: bool, actor: str) -> dict:
    text = text.lstrip("﻿")
    first = text.splitlines()[0] if text.strip() else ""
    delimiter = ";" if first.count(";") >= first.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    if not rows:
        return {"created": 0, "updated": 0, "skipped": 0, "errors": ["Arquivo vazio"]}
    cols = _column_map(rows[0])
    if "username" not in cols:
        return {"created": 0, "updated": 0, "skipped": 0,
                "errors": ["Cabeçalho precisa ter a coluna 'usuario' (ou 'username')"]}

    def cell(row: list[str], key: str) -> str | None:
        idx = cols.get(key)
        return clean(row[idx]) if idx is not None and idx < len(row) else None

    created = updated = skipped = 0
    errors: list[str] = []
    for line, row in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in row):
            continue
        username = normalize_username(cell(row, "username") or "")
        if username == "desconhecido":
            errors.append(f"Linha {line}: usuário vazio")
            continue
        quota_raw = cell(row, "quota")
        credit_raw = cell(row, "credit")
        try:
            quota = int(quota_raw) if quota_raw else None
            credit = Decimal(credit_raw.replace(",", ".")) if credit_raw else None
            if quota is not None and quota < 0:
                raise ValueError
        except (ValueError, InvalidOperation):
            errors.append(f"Linha {line}: cota ou crédito inválido")
            continue
        user = db.scalar(select(User).where(User.username == username))
        if user is not None and not update_existing:
            skipped += 1
            continue
        if user is None:
            user = User(username=username, source="manual")
            db.add(user)
            created += 1
        else:
            updated += 1
        for field, key in (("display_name", "display_name"), ("email", "email"),
                           ("cost_center", "cost_center"), ("id_number", "id_number")):
            value = cell(row, key)
            if value is not None:
                setattr(user, field, value)
        dept = resolve_department(db, cell(row, "department"), cell(row, "cost_center"))
        if dept is not None:
            user.department_id = dept.id
        if quota is not None:
            user.monthly_page_quota = quota
        db.flush()
        if credit:
            add_credit(db, user, credit, "Importação CSV", actor)
    db.commit()
    return {"created": created, "updated": updated, "skipped": skipped, "errors": errors[:50]}
