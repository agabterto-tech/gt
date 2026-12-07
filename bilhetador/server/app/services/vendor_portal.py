"""Integração com o portal do fornecedor: logins por sede, sincronização e envio de pedidos.

A senha de cada sede fica criptografada (Fernet, chave derivada da BILHETADOR_SECRET_KEY com
um rótulo próprio). Trocar a SECRET_KEY invalida as senhas salvas, que precisam ser digitadas de novo.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import PortalAccount, PortalEquipment, PortalOrder, Printer, ServiceTicket, Vendor
from app.services import futura

log = logging.getLogger("bilhetador.portal")

# Testes injetam um httpx.MockTransport aqui
transport: httpx.BaseTransport | None = None

ORDER_TO_TICKET = {"andamento": "em_atendimento", "finalizada": "resolvido"}
ORDER_LABEL = {"aberta": "Aberta", "andamento": "Em andamento", "finalizada": "Finalizada", "outro": "Outra"}


# ---------------------------------------------------------------- senha
def _fernet(settings: Settings) -> Fernet:
    digest = hashlib.sha256(b"bilhetador-portal:" + settings.secret_key.get_secret_value().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(settings: Settings, password: str) -> str:
    return _fernet(settings).encrypt(password.encode()).decode()


def decrypt(settings: Settings, token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet(settings).decrypt(token.encode()).decode()
    except InvalidToken:
        return None


def client(acc: PortalAccount, settings: Settings | None = None) -> futura.FuturaClient:
    pw = decrypt(settings or get_settings(), acc.password_enc)
    if pw is None:
        raise futura.PortalAuthError("Senha salva ilegível (a SECRET_KEY mudou?): digite a senha de novo")
    return futura.FuturaClient(acc.username, pw, acc.base_url, transport=transport)


def norm_serial(s: str | None) -> str:
    return re.sub(r"[^0-9A-Z]", "", (s or "").upper())


def _aware(d: datetime | None) -> datetime | None:
    return d if d is None or d.tzinfo else d.replace(tzinfo=UTC)


# ---------------------------------------------------------------- sincronização
def _link_printers(db: Session, acc: PortalAccount, items: list[PortalEquipment]) -> int:
    by_serial = {norm_serial(p.serial_number): p for p in db.scalars(select(Printer).where(Printer.serial_number.is_not(None)))
                 if norm_serial(p.serial_number)}
    linked = 0
    for e in items:
        if e.link_manual:
            continue
        p = by_serial.get(norm_serial(e.serial))
        e.printer_id = p.id if p else None
        if p:
            linked += 1
            if p.vendor_id is None and acc.vendor_id:
                p.vendor_id = acc.vendor_id
    return linked


def _apply_orders(db: Session, acc: PortalAccount, orders: list[futura.Order], now: datetime) -> list[str]:
    from app.services import tickets as tsvc

    equip = {e.remote_id: e for e in db.scalars(select(PortalEquipment).where(PortalEquipment.account_id == acc.id))}
    existing = {o.number: o for o in db.scalars(select(PortalOrder).where(PortalOrder.account_id == acc.id))}
    changes = []
    for o in orders:
        row = existing.get(o.number)
        if row is None:
            row = PortalOrder(account_id=acc.id, number=o.number)
            db.add(row)
        row.status, row.status_text = o.status, o.status_text[:64]
        row.created_at = o.created_at.replace(tzinfo=tsvc._tz()).astimezone(UTC) if o.created_at else None
        row.model, row.location, row.equipment_remote_id = o.model[:128], o.location[:255], o.equipment_id
        eq = equip.get(o.equipment_id) if o.equipment_id else None
        row.printer_id = eq.printer_id if eq else None
        row.seen_at = now
        # Chamado do Bilhetador com o nº desta OS como protocolo do fornecedor
        t = db.scalar(select(ServiceTicket).where(ServiceTicket.vendor_ref == str(o.number))
                      .where(ServiceTicket.status.in_(("aberto", "enviado", "em_atendimento"))).limit(1))
        if t is None:
            continue
        row.ticket_id = t.id
        target = ORDER_TO_TICKET.get(o.status)
        if target and target != t.status:
            old = t.status
            t.status = target
            if target == "resolvido":
                t.resolved_at, t.resolved_by = now, "portal"
            tsvc.event(db, t, "portal", "situacao",
                       f"OS {o.number} no portal: {o.status_text}. {tsvc.STATUS_LABEL[old]} → {tsvc.STATUS_LABEL[target]}")
            changes.append(f"{tsvc.protocol(t)} → {tsvc.STATUS_LABEL[target]}")
    return changes


def sync(db: Session, acc: PortalAccount, settings: Settings | None = None) -> str:
    """Lê equipamentos e OS da sede. Nunca levanta exceção: o resultado fica em last_status."""
    now = datetime.now(UTC)
    acc.last_sync_at = now
    try:
        with client(acc, settings) as c:
            eqs = c.equipments()
            orders = c.orders()
    except futura.PortalError as exc:
        acc.last_status = f"Falha: {exc}"[:255]
        log.warning("Portal %s: %s", acc.label, exc)
        db.commit()
        return acc.last_status
    current = {e.remote_id: e for e in db.scalars(select(PortalEquipment).where(PortalEquipment.account_id == acc.id))}
    seen = []
    for e in eqs:
        row = current.pop(e.remote_id, None)
        if row is None:
            row = PortalEquipment(account_id=acc.id, remote_id=e.remote_id)
            db.add(row)
        row.serial, row.brand, row.model, row.location = e.serial[:64], e.brand[:64], e.model[:128], e.location[:255]
        row.seen_at, row.gone = now, False
        seen.append(row)
    for row in current.values():
        row.gone = True
    db.flush()
    linked = _link_printers(db, acc, seen)
    db.flush()
    changes = _apply_orders(db, acc, orders, now)
    running = sum(o.status == "andamento" for o in orders)
    acc.last_ok_at = now
    acc.last_status = (f"OK: {len(eqs)} equipamentos ({linked} ligados a impressoras), {len(orders)} OS "
                       f"({running} em andamento)" + (f"; {len(changes)} chamado(s) atualizados" if changes else ""))[:255]
    db.commit()
    return acc.last_status


def sync_due(db: Session, settings: Settings | None = None) -> list[str]:
    settings = settings or get_settings()
    minutes = settings.portal_sync_minutes
    if minutes <= 0:
        return []
    limit = datetime.now(UTC) - timedelta(minutes=minutes)
    out = []
    for acc in db.scalars(select(PortalAccount).where(PortalAccount.active.is_(True))).all():
        if acc.last_sync_at is None or _aware(acc.last_sync_at) <= limit:
            out.append(f"{acc.label}: {sync(db, acc, settings)}")
    return out


# ---------------------------------------------------------------- pedidos
def link_for(db: Session, printer_id: int | None) -> tuple[PortalEquipment, PortalAccount] | None:
    if not printer_id:
        return None
    for e in db.scalars(select(PortalEquipment).where(PortalEquipment.printer_id == printer_id, PortalEquipment.gone.is_(False))):
        acc = db.get(PortalAccount, e.account_id)
        if acc and acc.active:
            return e, acc
    return None


def toner_color(supply_name: str | None) -> str:
    s = (supply_name or "").lower()
    if "cian" in s or "cyan" in s:
        return "cyan"
    if "magenta" in s:
        return "magenta"
    if "amarel" in s or "yellow" in s:
        return "yellow"
    return "pb"


@dataclass(frozen=True)
class PortalResult:
    ok: bool
    message: str


def submit_ticket(db: Session, t: ServiceTicket, actor: str, settings: Settings | None = None) -> PortalResult | None:
    """Envia o chamado pelo portal quando a impressora está ligada a um equipamento de uma sede.

    Retorna None quando o portal não se aplica (sem vínculo ou tipo ainda não suportado),
    para o chamado seguir por e-mail.
    """
    from app.services import tickets as tsvc

    link = link_for(db, t.printer_id)
    if link is None or t.kind != "insumo":
        return None
    eq, acc = link
    if not t.meter:
        msg = "Portal: falta o contador atual do equipamento; seguiu por e-mail"
        t.portal_status = msg
        tsvc.event(db, t, actor, "portal", msg)
        return PortalResult(False, msg)
    color = toner_color(t.supply_name)
    try:
        with client(acc, settings) as c:
            answer = c.request_toner(eq.remote_id, **{color: t.meter})
    except futura.PortalError as exc:
        msg = f"Portal ({acc.label}) recusou: {exc}"[:255]
        t.portal_status = msg
        tsvc.event(db, t, actor, "portal", msg)
        log.warning("Pedido de toner %s no portal falhou: %s", t.id, exc)
        return PortalResult(False, msg)
    label = {"pb": "preto", "cyan": "ciano", "magenta": "magenta", "yellow": "amarelo"}[color]
    msg = f"Pedido de toner {label} registrado no portal ({acc.label}, N/S {eq.serial}, contador {t.meter}). {answer}"[:255]
    t.portal_status = msg
    t.sent_at = datetime.now(UTC)
    if t.status == "aberto":
        t.status = "enviado"
    if t.vendor_id is None:
        t.vendor_id = acc.vendor_id
    tsvc.event(db, t, actor, "portal", msg)
    return PortalResult(True, msg)


def send_reading(db: Session, eq: PortalEquipment, values: dict, settings: Settings | None = None) -> str:
    acc = db.get(PortalAccount, eq.account_id)
    if acc is None or not acc.active:
        raise futura.PortalError("Login da sede inativo")
    with client(acc, settings) as c:
        return c.add_reading(eq.remote_id, **values)


def account_out(db: Session, acc: PortalAccount) -> dict:
    eqs = db.scalars(select(PortalEquipment).where(PortalEquipment.account_id == acc.id, PortalEquipment.gone.is_(False))).all()
    v = db.get(Vendor, acc.vendor_id) if acc.vendor_id else None
    running = db.scalars(select(PortalOrder.id).where(PortalOrder.account_id == acc.id, PortalOrder.status == "andamento")).all()
    return {"id": acc.id, "label": acc.label, "vendor_id": acc.vendor_id, "vendor": v.name if v else None,
            "base_url": acc.base_url, "username": acc.username, "has_password": bool(acc.password_enc),
            "active": acc.active, "last_sync_at": acc.last_sync_at, "last_ok_at": acc.last_ok_at,
            "last_status": acc.last_status, "equipment": len(eqs), "linked": sum(e.printer_id is not None for e in eqs),
            "orders_running": len(running), "updated_by": acc.updated_by, "updated_at": acc.updated_at}
