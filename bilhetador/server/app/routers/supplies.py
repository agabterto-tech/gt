"""Insumos: estoque (itens e movimentações) e níveis de toner lidos nas impressoras."""
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import (
    AlertIncident, Printer, PrinterSupply, PrintJob, PrintServer, ServiceTicket, SupplyItem, SupplyMovement, SupplyReading, Vendor,
)
from app.schemas import MovementIn, SupplyItemIn, SupplyItemOut, SupplyItemUpdate
from app.security import Principal, audit, current_principal, require
from app.services import alert_config
from app.services.exporter import Col, export
from app.services.periods import today_local, tz

router = APIRouter(prefix="/api/v1/supplies", tags=["insumos"])


def supply_severity(level_pct: int | None) -> str:
    if level_pct is None:
        return "desconhecido"
    r = alert_config.current()
    return "critico" if level_pct <= r.supply_crit_pct else "atencao" if level_pct <= r.supply_warn_pct else "ok"


def stock_severity(item: SupplyItem) -> str:
    return "critico" if item.quantity <= 0 else "atencao" if item.quantity <= item.min_quantity else "ok"


def _item(db: Session, item_id: int) -> SupplyItem:
    item = db.get(SupplyItem, item_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item não encontrado")
    return item


def _out(item: SupplyItem) -> dict:
    return {**SupplyItemOut.model_validate(item).model_dump(), "severity": stock_severity(item)}


@router.get("/levels")
def levels(db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> list[dict]:
    """Insumos por impressora, do mais crítico para o mais cheio."""
    rows = db.execute(
        select(PrinterSupply, Printer.name, Printer.location, PrintServer.name)
        .join(Printer, Printer.id == PrinterSupply.printer_id).join(PrintServer, PrintServer.id == Printer.server_id)
        .where(Printer.active.is_(True))).all()
    out = [{"id": s.id, "printer_id": s.printer_id, "printer": pn, "location": loc, "server": sn, "name": s.name,
            "kind": s.kind, "color": s.color, "level_pct": s.level_pct, "severity": supply_severity(s.level_pct),
            "updated_at": s.updated_at} for s, pn, loc, sn in rows]
    order = {"critico": 0, "atencao": 1, "desconhecido": 2, "ok": 3}
    return sorted(out, key=lambda r: (order[r["severity"]], r["level_pct"] if r["level_pct"] is not None else 101, r["printer"]))


@router.get("/items", response_model=list[dict])
def list_items(db: Session = Depends(get_db), _: Principal = Depends(current_principal)):
    return [_out(i) for i in db.scalars(select(SupplyItem).order_by(SupplyItem.kind, SupplyItem.name))]


@router.post("/items", status_code=201)
def create_item(body: SupplyItemIn, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_insumos"))) -> dict:
    item = SupplyItem(**body.model_dump(exclude={"quantity"}), quantity=0)
    db.add(item)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um item com esse nome") from None
    if body.quantity:
        db.add(SupplyMovement(item_id=item.id, quantity=body.quantity, comment="Estoque inicial", actor=admin.username))
        item.quantity = body.quantity
    audit(db, admin, "insumo_criado", f"{item.name} ({body.quantity})")
    db.commit()
    return _out(item)


@router.patch("/items/{item_id}")
def update_item(item_id: int, body: SupplyItemUpdate, db: Session = Depends(get_db),
                admin: Principal = Depends(require("gerir_insumos"))) -> dict:
    item = _item(db, item_id)
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        if value is None and field in ("name", "kind", "unit", "min_quantity", "active"):
            continue
        setattr(item, field, value)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um item com esse nome") from None
    audit(db, admin, "insumo_alterado", f"{item.name}: {changes}")
    db.commit()
    return _out(item)


@router.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item(item_id: int, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_insumos"))):
    item = _item(db, item_id)
    if db.scalar(select(func.count()).select_from(SupplyMovement).where(SupplyMovement.item_id == item_id)):
        raise HTTPException(status.HTTP_409_CONFLICT, "O item tem movimentações. Desative-o em vez de excluir.")
    audit(db, admin, "insumo_excluido", item.name)
    db.delete(item)
    db.commit()


@router.post("/items/{item_id}/movements", status_code=201)
def add_movement(item_id: int, body: MovementIn, db: Session = Depends(get_db),
                 admin: Principal = Depends(require("gerir_insumos"))) -> dict:
    item = _item(db, item_id)
    if body.quantity == 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Informe uma quantidade diferente de zero")
    if body.printer_id is not None and db.get(Printer, body.printer_id) is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Impressora inexistente")
    if item.quantity + body.quantity < 0:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Estoque insuficiente: há {item.quantity} {item.unit}")
    item.quantity += body.quantity
    db.add(SupplyMovement(item_id=item.id, quantity=body.quantity, printer_id=body.printer_id,
                          comment=(body.comment or "").strip() or None, actor=admin.username))
    audit(db, admin, "estoque_movimentado", f"{item.name}: {body.quantity:+d} (saldo {item.quantity})")
    db.commit()
    return _out(item)


@router.get("/movements")
def movements(item_id: int | None = None, limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db),
              _: Principal = Depends(current_principal)) -> list[dict]:
    stmt = (select(SupplyMovement, SupplyItem.name, SupplyItem.unit, Printer.name)
            .join(SupplyItem, SupplyItem.id == SupplyMovement.item_id)
            .outerjoin(Printer, Printer.id == SupplyMovement.printer_id)
            .order_by(SupplyMovement.at.desc()).limit(limit))
    if item_id:
        stmt = stmt.where(SupplyMovement.item_id == item_id)
    return [{"id": m.id, "at": m.at, "item": iname, "unit": unit, "quantity": m.quantity, "printer": pname,
             "comment": m.comment, "actor": m.actor} for m, iname, unit, pname in db.execute(stmt)]


@router.get("/export")
def export_supplies(kind: str = Query("levels", pattern="^(levels|items|movements)$"),
                    fmt: str = Query("xlsx", pattern="^(csv|xlsx|pdf)$"), db: Session = Depends(get_db),
                    who: Principal = Depends(current_principal)):
    sev = {"critico": "Crítico", "atencao": "Atenção", "ok": "Normal", "desconhecido": "Sem leitura"}
    if kind == "levels":
        rows = [[r["printer"], r["location"], r["server"], r["name"], r["kind"], r["color"], r["level_pct"],
                 sev[r["severity"]], r["updated_at"]] for r in levels(db, who)]
        cols = [Col("Impressora", width=1.4), Col("Local", width=1.3), Col("Servidor"), Col("Insumo", width=1.4),
                Col("Tipo", width=0.8), Col("Cor", width=0.7), Col("Nível %", "int", 0.7), Col("Situação", width=0.8),
                Col("Leitura", "datetime", 1.2)]
        title = "Níveis de insumos nas impressoras"
    elif kind == "items":
        rows = [[i["name"], i["kind"], i["compatible_models"], i["quantity"], i["min_quantity"], i["unit"],
                 i["unit_cost"], sev[i["severity"]], "Sim" if i["active"] else "Não"] for i in list_items(db, who)]
        cols = [Col("Item", width=1.6), Col("Tipo", width=0.8), Col("Modelos compatíveis", width=1.8), Col("Saldo", "int"),
                Col("Mínimo", "int"), Col("Unid.", width=0.5), Col("Custo unit.", "money"), Col("Situação"),
                Col("Ativo", width=0.5)]
        title = "Estoque de insumos"
    else:
        rows = [[m["at"], m["item"], m["quantity"], m["unit"], m["printer"], m["comment"], m["actor"]]
                for m in movements(None, 500, db, who)]
        cols = [Col("Quando", "datetime", 1.2), Col("Item", width=1.6), Col("Qtd.", "int", 0.6), Col("Unid.", width=0.5),
                Col("Impressora", width=1.2), Col("Observação", width=2), Col("Por")]
        title = "Movimentações de estoque"
    return export(fmt, filename=f"insumos-{kind}", title=title, cols=cols, rows=rows, author=who.username)


# ---------- detalhes (clique na impressora / no item) ----------
def forecast(readings: list[tuple[datetime, int]]) -> dict:
    """Consumo médio (% por dia) desde a última troca e previsão de quando acaba."""
    if len(readings) < 2:
        return {"pct_per_day": None, "days_left": None, "empty_on": None, "last_refill": None}
    start = 0
    for i in range(1, len(readings)):
        if readings[i][1] > readings[i - 1][1] + 15:   # subiu muito: troca de cartucho
            start = i
    seg = readings[start:]
    last_refill = readings[start][0] if start else None
    if len(seg) < 2:
        return {"pct_per_day": None, "days_left": None, "empty_on": None, "last_refill": last_refill}
    t0 = seg[0][0]
    xs = [(t - t0).total_seconds() / 86400 for t, _ in seg]
    ys = [v for _, v in seg]
    if xs[-1] < 0.5:
        return {"pct_per_day": None, "days_left": None, "empty_on": None, "last_refill": last_refill}
    n, mx, my = len(xs), sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs) or 1
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / den
    if slope >= -0.01:
        return {"pct_per_day": 0.0, "days_left": None, "empty_on": None, "last_refill": last_refill}
    days = max(0.0, ys[-1] / -slope)
    return {"pct_per_day": round(-slope, 2), "days_left": round(days, 1),
            "empty_on": (seg[-1][0] + timedelta(days=days)).date(), "last_refill": last_refill, "n": n}


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@router.get("/printers/{printer_id}")
def printer_health(printer_id: int, db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> dict:
    """Ficha da impressora: insumos com tendência e previsão, falhas, trocas e uso."""
    from app.routers.alerts import incident_out
    from app.services import reports

    p = db.get(Printer, printer_id)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Impressora não encontrada")
    srv = db.get(PrintServer, p.server_id)
    vendor = db.get(Vendor, p.vendor_id) if p.vendor_id else None
    from app.services import tickets as tickets_svc
    since = datetime.now(UTC) - timedelta(days=90)
    series: dict[str, list[tuple[datetime, int]]] = {}
    for r in db.scalars(select(SupplyReading).where(SupplyReading.printer_id == p.id, SupplyReading.at >= since)
                        .order_by(SupplyReading.at)):
        series.setdefault(r.name, []).append((_aware(r.at), r.level_pct))
    supplies = []
    for s in db.scalars(select(PrinterSupply).where(PrinterSupply.printer_id == p.id).order_by(PrinterSupply.kind, PrinterSupply.name)):
        pts = series.get(s.name, [])
        supplies.append({"name": s.name, "kind": s.kind, "color": s.color, "level_pct": s.level_pct,
                         "severity": supply_severity(s.level_pct), "updated_at": s.updated_at,
                         "history": [{"at": t, "pct": v} for t, v in pts[-200:]], **forecast(pts)})
    order = {"critico": 0, "atencao": 1, "desconhecido": 2, "ok": 3}
    supplies.sort(key=lambda x: (order[x["severity"]], x["name"]))
    moves = db.execute(select(SupplyMovement, SupplyItem.name, SupplyItem.unit).join(SupplyItem, SupplyItem.id == SupplyMovement.item_id)
                       .where(SupplyMovement.printer_id == p.id).order_by(SupplyMovement.at.desc()).limit(30)).all()
    incidents = db.scalars(select(AlertIncident).where(AlertIncident.ref_kind == "printer", AlertIncident.ref_id == p.id)
                           .order_by(AlertIncident.opened_at.desc()).limit(30)).all()
    today = today_local()
    usage = reports.daily(db, today - timedelta(days=29), today, where=(PrintJob.printer_id == p.id,))
    model = (p.driver or "").lower()
    stock = [_out(i) for i in db.scalars(select(SupplyItem).where(SupplyItem.active.is_(True)).order_by(SupplyItem.name))
             if i.compatible_models and model and any(w.strip().lower() in model for w in i.compatible_models.split(",") if len(w.strip()) >= 3)]
    return {
        "printer": {"id": p.id, "name": p.name, "server": srv.name if srv else None, "location": p.location, "driver": p.driver,
                    "host_address": p.host_address, "port_name": p.port_name, "share_name": p.share_name, "status": p.status,
                    "is_color": p.is_color, "inventory_at": p.inventory_at, "control_mode": p.control_mode, "active": p.active,
                    "serial_number": p.serial_number, "asset_tag": p.asset_tag, "vendor_id": p.vendor_id,
                    "vendor": vendor.name if vendor else None, "vendor_email": vendor.support_email if vendor else None},
        "tickets": [tickets_svc.out(db, t) for t in db.scalars(select(ServiceTicket).where(ServiceTicket.printer_id == p.id)
                                                              .order_by(ServiceTicket.opened_at.desc()).limit(30))],
        "supplies": supplies,
        "movements": [{"at": m.at, "item": n, "unit": u, "quantity": m.quantity, "comment": m.comment, "actor": m.actor}
                      for m, n, u in moves],
        "incidents": [incident_out(i) for i in incidents],
        "usage": {"days": usage, "pages_30d": sum(d["pages"] for d in usage), "color_30d": sum(d["color_pages"] for d in usage), "cost_30d": sum(d["cost"] for d in usage)},
        "compatible_stock": stock,
    }


@router.get("/items/{item_id}/detail")
def item_detail(item_id: int, db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> dict:
    """Ficha do item: saldo, cobertura em dias, consumo mensal, para onde foi e movimentações."""
    item = _item(db, item_id)
    moves = db.execute(select(SupplyMovement, Printer.name).outerjoin(Printer, Printer.id == SupplyMovement.printer_id)
                       .where(SupplyMovement.item_id == item.id).order_by(SupplyMovement.at.desc()).limit(300)).all()
    now = datetime.now(UTC)
    out_90 = -sum(m.quantity for m, _ in moves if m.quantity < 0 and _aware(m.at) >= now - timedelta(days=90))
    per_day = out_90 / 90
    months: dict[str, dict] = {}
    for m, _ in moves:
        key = _aware(m.at).astimezone(tz()).strftime("%Y-%m")
        d = months.setdefault(key, {"month": key, "in": 0, "out": 0})
        d["in" if m.quantity > 0 else "out"] += abs(m.quantity)
    printers: dict[str, int] = {}
    for m, pn in moves:
        if m.quantity < 0 and pn:
            printers[pn] = printers.get(pn, 0) + -m.quantity
    return {
        "item": _out(item),
        "stock_value": float(item.unit_cost * item.quantity) if item.unit_cost is not None else None,
        "out_90d": out_90, "per_month": round(per_day * 30, 1),
        "coverage_days": round(item.quantity / per_day) if per_day > 0 else None,
        "suggested_order": max(0, round(per_day * 60) + item.min_quantity - item.quantity) if per_day > 0 else None,
        "months": sorted(months.values(), key=lambda x: x["month"])[-12:],
        "printers": sorted(({"printer": k, "quantity": v} for k, v in printers.items()), key=lambda x: -x["quantity"])[:10],
        "movements": [{"id": m.id, "at": m.at, "quantity": m.quantity, "printer": pn, "comment": m.comment, "actor": m.actor}
                      for m, pn in moves],
    }
