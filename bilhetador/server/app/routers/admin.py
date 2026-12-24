"""Cadastros: servidores, impressoras (tarifas), setores, usuários (cotas), sincronização AD e auditoria."""
from datetime import UTC, date, datetime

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
    PrinterCreate,
    PrinterOut,
    PrinterUpdate,
    ServerCreate,
    ServerCreated,
    ServerOut,
)
from app.security import Principal, audit, current_principal, hash_api_key, new_api_key, require
from app.services.periods import local_range
from app.services import ad, reports
from app.services.exporter import Col, export
from app.services.manual import MANUAL_SERVER, manual_server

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
def create_server(body: ServerCreate, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_servidores"))):
    if body.name.upper() == MANUAL_SERVER:
        raise HTTPException(status.HTTP_409_CONFLICT, "Nome reservado para lançamentos manuais")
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
def rotate_key(server_id: int, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_servidores"))):
    server = _get(db, PrintServer, server_id)
    key = new_api_key()
    server.api_key_hash = hash_api_key(key)
    audit(db, admin, "chave_rotacionada", server.name)
    db.commit()
    return ServerCreated.model_validate({**ServerOut.model_validate(server).model_dump(), "api_key": key})


@router.patch("/servers/{server_id}", response_model=ServerOut)
def update_server(server_id: int, active: bool, db: Session = Depends(get_db),
                  admin: Principal = Depends(require("gerir_servidores"))):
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
                   admin: Principal = Depends(require("gerir_impressoras"))):
    printer = _get(db, Printer, printer_id)
    changes = body.model_dump(exclude_unset=True)
    if "control_mode" in changes and not admin.can("gerir_regras"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sem permissão: ligar o controle nas filas")
    if changes.get("control_mode") and printer.server.name == MANUAL_SERVER:
        raise HTTPException(422, "Impressoras manuais não têm fila para controlar")
    if changes.get("vendor_id") is not None:
        from app.models import Vendor
        if db.get(Vendor, changes["vendor_id"]) is None:
            raise HTTPException(422, "Fornecedor não encontrado")
    for key in ("serial_number", "asset_tag"):
        if key in changes:
            changes[key] = (changes[key] or "").strip() or None
    for field, value in changes.items():
        setattr(printer, field, value)
    audit(db, admin, "impressora_alterada", f"{printer.name}: {changes}")
    db.commit()
    return printer


@router.post("/printers", response_model=PrinterOut, status_code=201)
def create_printer(body: PrinterCreate, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_impressoras"))):
    """Cadastro manual (copiadora ou impressora sem agente). Sem servidor, entra no grupo MANUAL."""
    server = _get(db, PrintServer, body.server_id) if body.server_id else manual_server(db)
    printer = Printer(**body.model_dump(exclude={"server_id"}), server_id=server.id, active=True)
    db.add(printer)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe uma impressora com esse nome nesse servidor") from None
    audit(db, admin, "impressora_criada", f"{printer.name} ({server.name})")
    db.commit()
    return printer


# ---------- setores ----------
@router.get("/departments", response_model=list[DepartmentOut])
def list_departments(db: Session = Depends(get_db), _: Principal = Depends(current_principal)):
    return db.scalars(select(Department).order_by(Department.name)).all()


@router.post("/departments", response_model=DepartmentOut, status_code=201)
def create_department(body: DepartmentUpsert, db: Session = Depends(get_db),
                      admin: Principal = Depends(require("gerir_setores"))):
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
                      admin: Principal = Depends(require("gerir_setores"))):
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
def delete_department(dept_id: int, db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_setores"))):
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
def ad_sync(db: Session = Depends(get_db), admin: Principal = Depends(require("gerir_usuarios"))) -> dict:
    try:
        result = ad.sync_users(db, get_settings())
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    audit(db, admin, "ad_sync", str(result))
    db.commit()
    return result


AUDIT_LABELS = {
    "login": "Login no painel", "login_falhou": "Login recusado", "acesso_criado": "Acesso criado",
    "acesso_alterado": "Acesso alterado", "acesso_excluido": "Acesso excluído", "acesso_senha_definida": "Senha de acesso definida",
    "acesso_em_lote": "Ação em lote em acessos", "acesso_bloqueado": "Acesso bloqueado por tentativas",
    "acesso_desbloqueado": "Acesso desbloqueado", "acesso_2fa_redefinido": "Duas etapas redefinidas pelo administrador",
    "perfil_criado": "Perfil de acesso criado", "perfil_alterado": "Perfil de acesso alterado",
    "perfil_excluido": "Perfil de acesso excluído", "politica_alterada": "Política de segurança alterada",
    "sessao_encerrada": "Sessão encerrada", "senha_propria_alterada": "Trocou a própria senha",
    "2fa_ativado": "Ativou a verificação em duas etapas", "2fa_desativado": "Desativou a verificação em duas etapas",
    "2fa_codigos_gerados": "Gerou novos códigos de recuperação", "logout": "Saiu do painel",
    "ad_sync": "Sincronização com o AD", "alerta_teste": "E-mail de teste de alerta", "alertas_verificados": "Verificação de alertas",
    "chave_rotacionada": "Chave de agente trocada", "servidor_criado": "Servidor cadastrado", "servidor_ativo": "Servidor ativado",
    "servidor_inativo": "Servidor desativado", "destinatario_criado": "Destinatário de alerta criado",
    "destinatario_alterado": "Destinatário de alerta alterado", "destinatario_excluido": "Destinatário de alerta excluído",
    "estoque_movimentado": "Movimentação de estoque", "insumo_criado": "Item de estoque criado",
    "insumo_alterado": "Item de estoque alterado", "insumo_excluido": "Item de estoque excluído",
    "impressao_manual": "Impressão lançada manualmente", "impressora_criada": "Impressora cadastrada",
    "impressora_alterada": "Impressora ou tarifa alterada", "saldo_ajustado": "Saldo ajustado",
    "setor_criado": "Setor criado", "setor_alterado": "Setor alterado", "setor_excluido": "Setor excluído",
    "usuario_criado": "Usuário criado", "usuario_alterado": "Usuário alterado", "usuario_excluido": "Usuário excluído",
    "usuarios_em_lote": "Ação em lote em usuários", "usuarios_importados": "Importação de usuários",
    "relatorio_exportado": "Relatório exportado",
    "grupo_criado": "Grupo criado", "grupo_alterado": "Grupo alterado", "grupo_excluido": "Grupo excluído",
    "grupo_membros": "Membros de grupo alterados", "reembolso_pedido": "Reembolso pedido",
    "reembolso_aprovado": "Reembolso aprovado", "reembolso_recusado": "Reembolso recusado",
    "agendamento_criado": "Relatório agendado criado", "agendamento_alterado": "Relatório agendado alterado",
    "agendamento_excluido": "Relatório agendado excluído", "agendamento_enviado": "Relatório agendado enviado",
    "regra_criada": "Regra de impressão criada", "regra_alterada": "Regra de impressão alterada",
    "regra_excluida": "Regra de impressão excluída", "impressao_liberada": "Impressão retida liberada",
    "impressao_cancelada": "Impressão retida cancelada", "identidade_alterada": "Identidade dos relatórios alterada",
    "alerta_reconhecido": "Alerta reconhecido",
    "smtp_alterado": "Servidor de e-mail alterado",
    "regras_alerta_alteradas": "Regras de alerta alteradas",
    "chamado_aberto": "Chamado aberto",
    "chamado_atualizado": "Chamado atualizado",
    "chamado_reenviado": "Chamado reenviado ao fornecedor",
    "fornecedor_salvo": "Fornecedor salvo",
    "fornecedor_excluido": "Fornecedor excluído",
    "portal_acesso_salvo": "Login do portal do fornecedor salvo",
    "portal_acesso_excluido": "Login do portal do fornecedor excluído",
    "portal_sincronizado": "Portal do fornecedor sincronizado",
    "portal_vinculo": "Equipamento do portal vinculado",
    "portal_leitura": "Leitura enviada ao portal",
    "smtp_removido": "Servidor de e-mail removido",
    "smtp_testado": "Teste do servidor de e-mail",
}


def _audit_query(q, actor, action, start, end):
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
    return stmt


@router.get("/audit")
def list_audit(limit: int = Query(100, ge=1, le=1000), q: str | None = Query(None, max_length=100),
               actor: str | None = Query(None, max_length=128), action: str | None = Query(None, max_length=64),
               start: date | None = None, end: date | None = None, db: Session = Depends(get_db),
               _: Principal = Depends(require("ver_auditoria"))) -> list[dict]:
    rows = db.scalars(_audit_query(q, actor, action, start, end).order_by(AuditLog.at.desc()).limit(limit))
    return [{"at": r.at, "actor": r.actor, "action": r.action, "label": AUDIT_LABELS.get(r.action, r.action),
             "detail": r.detail} for r in rows]


@router.get("/audit/actions")
def audit_actions(db: Session = Depends(get_db), _: Principal = Depends(require("ver_auditoria"))) -> list[dict]:
    keys = set(db.scalars(select(AuditLog.action).distinct())) | set(AUDIT_LABELS)
    return sorted(({"key": k, "label": AUDIT_LABELS.get(k, k)} for k in keys), key=lambda x: x["label"])


@router.get("/audit/export")
def export_audit(fmt: str = Query("pdf", pattern="^(csv|xlsx|pdf)$"), q: str | None = Query(None, max_length=100),
                 actor: str | None = Query(None, max_length=128), action: str | None = Query(None, max_length=64),
                 start: date | None = None, end: date | None = None, db: Session = Depends(get_db),
                 who: Principal = Depends(require("ver_auditoria"))):
    """Relatório de auditoria com filtros, resumo por ação e hash do conteúdo no rodapé do PDF."""
    stmt = _audit_query(q, actor, action, start, end)
    rows = db.scalars(stmt.order_by(AuditLog.at.desc()).limit(50_000)).all()
    by_action: dict[str, int] = {}
    for r in rows:
        by_action[r.action] = by_action.get(r.action, 0) + 1
    actors = len({r.actor for r in rows})
    filters = {k: v for k, v in {
        "Período": f"{(start or end):%d/%m/%Y} a {(end or start):%d/%m/%Y}" if (start or end) else "todo o histórico",
        "Quem": actor, "Ação": AUDIT_LABELS.get(action, action) if action else None, "Detalhe contém": q}.items() if v}
    top = sorted(by_action.items(), key=lambda x: -x[1])[:6]
    summary = [("Eventos", str(len(rows))), ("Pessoas distintas", str(actors)),
               ("Logins recusados", str(by_action.get("login_falhou", 0))),
               ("Ações mais frequentes", "; ".join(f"{AUDIT_LABELS.get(k, k)} ({n})" for k, n in top) or "-")]
    data = [[r.at, r.actor, AUDIT_LABELS.get(r.action, r.action), r.detail] for r in rows]
    cols = [Col("Quando", "datetime", 1.3), Col("Quem", width=1.1), Col("Ação", width=1.6), Col("Detalhe", width=4)]
    audit(db, who, "relatorio_exportado", f"auditoria.{fmt} ({len(rows)} eventos)")
    db.commit()
    return export(fmt, filename=f"auditoria-{datetime.now(UTC):%Y%m%d-%H%M}", title="Relatório de auditoria",
                  cols=cols, rows=data, filters=filters, author=who.username, summary=summary)


@router.get("/printers/export")
def export_printers(fmt: str = Query("xlsx", pattern="^(csv|xlsx|pdf)$"), db: Session = Depends(get_db),
                    who: Principal = Depends(current_principal)):
    s = get_settings()
    servers = {x.id: x.name for x in db.scalars(select(PrintServer))}
    rows = [[p.name, servers.get(p.server_id), p.location, p.host_address or p.port_name, p.driver,
             "Sim" if p.is_color else "Não", p.cost_mono if p.cost_mono is not None else s.default_cost_mono,
             p.cost_color if p.cost_color is not None else s.default_cost_color, p.status, "Sim" if p.active else "Não"]
            for p in db.scalars(select(Printer).order_by(Printer.name))]
    cols = [Col("Impressora", width=1.6), Col("Servidor"), Col("Local", width=1.3), Col("IP / porta", width=1.2),
            Col("Driver", width=2), Col("Colorida", width=0.6), Col("R$/pág PB", "money", 0.8),
            Col("R$/pág cor", "money", 0.8), Col("Status", width=0.8), Col("Ativa", width=0.5)]
    return export(fmt, filename="impressoras", title="Impressoras e tarifas", cols=cols, rows=rows, author=who.username)


@router.get("/departments/export")
def export_departments(fmt: str = Query("xlsx", pattern="^(csv|xlsx|pdf)$"), db: Session = Depends(get_db),
                       who: Principal = Depends(current_principal)):
    rows = [[d.name, d.cost_center, d.monthly_page_quota] for d in db.scalars(select(Department).order_by(Department.name))]
    return export(fmt, filename="setores", title="Setores e centros de custo", author=who.username, rows=rows,
                  cols=[Col("Setor", width=2), Col("Centro de custo"), Col("Cota mensal (págs.)", "int")])


@router.get("/servers/export")
def export_servers(fmt: str = Query("xlsx", pattern="^(csv|xlsx|pdf)$"), db: Session = Depends(get_db),
                   who: Principal = Depends(current_principal)):
    rows = [[x["name"], x["description"], x["agent_version"], x["last_seen_at"], "Online" if x["online"] else "Sem contato"]
            for x in reports.servers_status(db)]
    return export(fmt, filename="servidores", title="Servidores de impressão", author=who.username, rows=rows,
                  cols=[Col("Servidor"), Col("Descrição", width=2), Col("Agente"), Col("Último contato", "datetime", 1.3),
                        Col("Situação")])
