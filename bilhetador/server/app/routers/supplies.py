"""Insumos: estoque (itens e movimentações) e níveis de toner lidos nas impressoras."""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Printer, PrinterSupply, PrintServer, SupplyItem, SupplyMovement
from app.schemas import MovementIn, SupplyItemIn, SupplyItemOut, SupplyItemUpdate
from app.security import Principal, audit, current_principal, require
from app.services.exporter import Col, export

router = APIRouter(prefix="/api/v1/supplies", tags=["insumos"])


def supply_severity(level_pct: int | None) -> str:
    if level_pct is None:
        return "desconhecido"
    s = get_settings()
    return "critico" if level_pct <= s.alert_supply_crit_pct else "atencao" if level_pct <= s.alert_supply_warn_pct else "ok"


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
