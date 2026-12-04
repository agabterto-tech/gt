"""Cadastros: servidores, impressoras (tarifas), setores, usuários (cotas), sincronização AD e auditoria."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import AuditLog, Department, PrintJob, Printer, PrintServer, User
from app.schemas import (
    DepartmentOut,
    DepartmentUpdate,
    DepartmentUpsert,
    PrinterOut,
    PrinterUpdate,
    ServerCreate,
    ServerCreated,
    ServerOut,
)
from app.security import Principal, audit, current_principal, hash_api_key, new_api_key, require_admin
from app.services.periods import local_range
from app.services import ad

router = APIRouter(prefix="/api/v1", tags=["administração"])


def _get(db: Session, model, obj_id: int):
    obj = db.get(model, obj_id)
    if obj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Registro não encontrado")
    return obj


# ---------- servidores de impressão ----------
@router.get("/servers", response_model=list[ServerOut])
def list_servers(db: Session = Depends(get_db), _: Principal = Depends(current_principal)):
    return db.scalars(select(PrintServer).order_by(PrintServer.name)).all()


@router.post("/servers", response_model=ServerCreated, status_code=201)
def create_server(body: ServerCreate, db: Session = Depends(get_db), admin: Principal = Depends(require_admin)):
    key = new_api_key()
    server = PrintServer(name=body.name.upper(), description=body.description, api_key_hash=hash_api_key(key))
    db.add(server)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Servidor já cadastrado") from None
    audit(db, admin, "servidor_criado", server.name)
    db.commit()
    return ServerCreated.model_validate({**ServerOut.model_validate(server).model_dump(), "api_key": key})


@router.post("/servers/{server_id}/rotate-key", response_model=ServerCreated)
def rotate_key(server_id: int, db: Session = Depends(get_db), admin: Principal = Depends(require_admin)):
    server = _get(db, PrintServer, server_id)
    key = new_api_key()
    server.api_key_hash = hash_api_key(key)
    audit(db, admin, "chave_rotacionada", server.name)
    db.commit()
    return ServerCreated.model_validate({**ServerOut.model_validate(server).model_dump(), "api_key": key})


@router.patch("/servers/{server_id}", response_model=ServerOut)
def update_server(server_id: int, active: bool, db: Session = Depends(get_db),
                  admin: Principal = Depends(require_admin)):
    server = _get(db, PrintServer, server_id)
    server.active = active
    audit(db, admin, "servidor_ativo" if active else "servidor_inativo", server.name)
    db.commit()
    return server


# ---------- impressoras e tarifas ----------
@router.get("/printers", response_model=list[PrinterOut])
def list_printers(db: Session = Depends(get_db), _: Principal = Depends(current_principal)):
    return db.scalars(select(Printer).order_by(Printer.name)).all()


@router.get("/pricing/defaults")
def pricing_defaults(_: Principal = Depends(current_principal)) -> dict:
    s = get_settings()
    return {"cost_mono": s.default_cost_mono, "cost_color": s.default_cost_color}


@router.patch("/printers/{printer_id}", response_model=PrinterOut)
def update_printer(printer_id: int, body: PrinterUpdate, db: Session = Depends(get_db),
                   admin: Principal = Depends(require_admin)):
    printer = _get(db, Printer, printer_id)
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(printer, field, value)
    audit(db, admin, "impressora_alterada", f"{printer.name}: {changes}")
    db.commit()
    return printer


# ---------- setores ----------
@router.get("/departments", response_model=list[DepartmentOut])
def list_departments(db: Session = Depends(get_db), _: Principal = Depends(current_principal)):
    return db.scalars(select(Department).order_by(Department.name)).all()


@router.post("/departments", response_model=DepartmentOut, status_code=201)
def create_department(body: DepartmentUpsert, db: Session = Depends(get_db),
                      admin: Principal = Depends(require_admin)):
    dept = Department(**body.model_dump())
    db.add(dept)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Setor já existe") from None
    audit(db, admin, "setor_criado", dept.name)
    db.commit()
    return dept


@router.patch("/departments/{dept_id}", response_model=DepartmentOut)
def update_department(dept_id: int, body: DepartmentUpdate, db: Session = Depends(get_db),
                      admin: Principal = Depends(require_admin)):
    dept = _get(db, Department, dept_id)
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Nome do setor é obrigatório")
    for field, value in changes.items():
        setattr(dept, field, value)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um setor com esse nome") from None
    audit(db, admin, "setor_alterado", f"{dept.name}: {changes}")
    db.commit()
    return dept


@router.delete("/departments/{dept_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_department(dept_id: int, db: Session = Depends(get_db), admin: Principal = Depends(require_admin)):
    dept = _get(db, Department, dept_id)
    if db.scalar(select(func.count()).select_from(PrintJob).where(PrintJob.department_id == dept_id)):
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "O setor tem histórico de impressões e não pode ser excluído. Renomeie-o ou zere a cota.")
    db.execute(update(User).where(User.department_id == dept_id).values(department_id=None))
    audit(db, admin, "setor_excluido", dept.name)
    db.delete(dept)
    db.commit()


# ---------- AD e auditoria ----------
@router.post("/ad/sync")
def ad_sync(db: Session = Depends(get_db), admin: Principal = Depends(require_admin)) -> dict:
    try:
        result = ad.sync_users(db, get_settings())
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    audit(db, admin, "ad_sync", str(result))
    db.commit()
    return result


@router.get("/audit")
def list_audit(limit: int = Query(100, ge=1, le=1000), q: str | None = Query(None, max_length=100),
               actor: str | None = Query(None, max_length=128), action: str | None = Query(None, max_length=64),
               start: date | None = None, end: date | None = None, db: Session = Depends(get_db),
               _: Principal = Depends(require_admin)) -> list[dict]:
    stmt = select(AuditLog)
    if q:
        stmt = stmt.where(func.lower(AuditLog.detail).like(f"%{q.lower()}%"))
    if actor:
        stmt = stmt.where(func.lower(AuditLog.actor).like(f"%{actor.lower()}%"))
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if start or end:
        lo, hi = local_range(start or end, end or start)
        stmt = stmt.where(AuditLog.at >= lo, AuditLog.at < hi)
    rows = db.scalars(stmt.order_by(AuditLog.at.desc()).limit(limit))
    return [{"at": r.at, "actor": r.actor, "action": r.action, "detail": r.detail} for r in rows]


@router.get("/audit/actions")
def audit_actions(db: Session = Depends(get_db), _: Principal = Depends(require_admin)) -> list[str]:
    return list(db.scalars(select(AuditLog.action).distinct().order_by(AuditLog.action)))
