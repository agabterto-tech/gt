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


def cnpj_valid(digits: str) -> bool:
    if len(digits) != 14 or not digits.isdigit() or len(set(digits)) == 1:
        return False

    def dv(base: str, weights: list[int]) -> str:
        r = sum(int(x) * w for x, w in zip(base, weights)) % 11
        return "0" if r < 2 else str(11 - r)

    w1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    return digits[12] == dv(digits[:12], w1) and digits[13] == dv(digits[:13], [6] + w1)


@dataclass(frozen=True)
class BulkRow:
    line: int
    label: str
    username: str
    password: str
    error: str | None = None


def parse_bulk(text: str) -> list[BulkRow]:
    """Linhas "Sede<TAB>Usuário<TAB>Senha" (também aceita ; ou 2+ espaços). Ignora o cabeçalho e linhas vazias."""
    rows = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        parts = [p.strip() for p in (raw.split("\t") if "\t" in raw else re.split(r";|\s{2,}", line)) if p.strip()]
        if len(parts) >= 2 and re.match(r"(?i)^(usu[aá]rio|login|cnpj)$", parts[1]):  # cabeçalho
            continue
        if len(parts) != 3:
            rows.append(BulkRow(n, parts[0] if parts else "", "", "", "esperado: sede, usuário e senha separados por TAB"))
            continue
        label, user, pw = parts
        digits = re.sub(r"\D", "", user)
        error = None
        if digits and len(digits) == len(re.sub(r"[.\-/\s]", "", user)) and not cnpj_valid(digits):
            error = f"CNPJ inválido ({len(digits)} dígitos)" if len(digits) != 14 else "CNPJ inválido (dígito verificador)"
        elif len(label) < 2 or len(label) > 128:
            error = "nome da sede deve ter de 2 a 128 caracteres"
        rows.append(BulkRow(n, label, digits or user, pw, error))
    return rows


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
            fill_printer(p, e, acc)
    return linked


def fill_printer(p: Printer, e: PortalEquipment, acc: PortalAccount | None) -> None:
    """Completa na impressora o que só o portal sabe (sem sobrescrever o que já foi cadastrado)."""
    if not p.serial_number:
        p.serial_number = e.serial
    if not p.asset_tag and e.asset_tag:
        p.asset_tag = e.asset_tag
    if p.vendor_id is None and acc and acc.vendor_id:
        p.vendor_id = acc.vendor_id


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
    info: dict[int, futura.EquipmentInfo] = {}
    try:
        with client(acc, settings) as c:
            eqs = c.equipments()
            orders = c.orders()
            try:  # patrimônio e cor vêm do formulário de Nova OS; se falhar, segue sem eles
                info = c.equipment_info()
            except futura.PortalError as exc:
                log.info("Portal %s: sem dados do formulário de OS (%s)", acc.label, exc)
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
        if e.remote_id in info:
            row.asset_tag, row.is_color = (info[e.remote_id].asset_tag or "")[:64] or None, info[e.remote_id].color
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
    if link is None:
        return None
    eq, acc = link
    if t.kind == "manutencao":
        return _open_order(db, t, actor, eq, acc, settings)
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


def _fail(db: Session, t: ServiceTicket, actor: str, msg: str) -> PortalResult:
    from app.services import tickets as tsvc

    t.portal_status = msg[:255]
    tsvc.event(db, t, actor, "portal", msg)
    return PortalResult(False, msg[:255])


def _open_order(db: Session, t: ServiceTicket, actor: str, eq: PortalEquipment, acc: PortalAccount,
                settings: Settings | None) -> PortalResult:
    from app.services import tickets as tsvc

    if t.vendor_ref:
        return PortalResult(False, f"Chamado já tem a OS {t.vendor_ref}")
    if not acc.requester_email:
        return _fail(db, t, actor, f"Portal: cadastre o e-mail do solicitante no login {acc.label}; seguiu por e-mail")
    proto = tsvc.protocol(t)
    defect = t.title + (f"\n\n{t.description}" if t.description else "")
    contact = " · ".join(x for x in (t.contact_name, t.contact_phone) if x)
    defect += f"\n\nProtocolo interno: {proto}" + (f"\nContato no local: {contact}" if contact else "")
    if t.priority == "urgente":
        defect = "URGENTE. " + defect
    try:
        with client(acc, settings) as c:
            before = {o.number for o in c.orders()}
            answer = c.open_order(eq.remote_id, requester=t.contact_name or t.opened_by, email=acc.requester_email,
                                  defect=defect, code=t.error_code or "", pb=t.meter or 0)
            number = next((answer.get(k) for k in ("os_id", "ordem_id", "numero", "id", "os") if str(answer.get(k) or "").isdigit()), None)
            if number is None:
                news = [o for o in c.orders() if o.number not in before and o.equipment_id == eq.remote_id]
                number = max((o.number for o in news), default=None)
    except futura.PortalError as exc:
        log.warning("OS do chamado %s no portal falhou: %s", t.id, exc)
        return _fail(db, t, actor, f"Portal ({acc.label}) recusou a OS: {exc}")
    t.sent_at = datetime.now(UTC)
    if t.status == "aberto":
        t.status = "enviado"
    if t.vendor_id is None:
        t.vendor_id = acc.vendor_id
    if number:
        t.vendor_ref = str(number)
    msg = (f"OS {number} aberta no portal" if number else "OS aberta no portal (número ainda não lido)") + \
        f" ({acc.label}, N/S {eq.serial})."
    t.portal_status = msg[:255]
    tsvc.event(db, t, actor, "portal", msg)
    if number:
        tsvc.event(db, t, "portal", "protocolo", f"Protocolo do fornecedor: {number}")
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
            "base_url": acc.base_url, "username": acc.username, "requester_email": acc.requester_email, "has_password": bool(acc.password_enc),
            "active": acc.active, "last_sync_at": acc.last_sync_at, "last_ok_at": acc.last_ok_at,
            "last_status": acc.last_status, "equipment": len(eqs), "linked": sum(e.printer_id is not None for e in eqs),
            "orders_running": len(running), "updated_by": acc.updated_by, "updated_at": acc.updated_at}
