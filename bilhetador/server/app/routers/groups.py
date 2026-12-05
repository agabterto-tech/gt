"""Grupos de usuários: cadastro, membros e consumo do mês."""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import GroupMember, PrintJob, User, UserGroup
from app.schemas import GroupIn, GroupUpdate, MembersIn
from app.security import Principal, audit, current_principal, require
from app.services.ingest import normalize_username
from app.services.periods import local_range, month_bounds, today_local

router = APIRouter(prefix="/api/v1/groups", tags=["grupos"])
manage = require("gerir_grupos")


def _get(db: Session, gid: int) -> UserGroup:
    g = db.get(UserGroup, gid)
    if g is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Grupo não encontrado")
    return g


@router.get("")
def list_groups(db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> list[dict]:
    lo, hi = local_range(*month_bounds(today_local()))
    members = dict(db.execute(select(GroupMember.group_id, func.count()).group_by(GroupMember.group_id)).all())
    pages = dict(db.execute(
        select(GroupMember.group_id, func.coalesce(func.sum(PrintJob.total_pages), 0))
        .join(PrintJob, PrintJob.user_id == GroupMember.user_id)
        .where(PrintJob.printed_at >= lo, PrintJob.printed_at < hi).group_by(GroupMember.group_id)).all())
    return [{"id": g.id, "name": g.name, "description": g.description, "monthly_page_quota": g.monthly_page_quota,
             "members": members.get(g.id, 0), "month_pages": int(pages.get(g.id, 0))}
            for g in db.scalars(select(UserGroup).order_by(UserGroup.name))]


@router.post("", status_code=201)
def create_group(body: GroupIn, db: Session = Depends(get_db), who: Principal = Depends(manage)) -> dict:
    g = UserGroup(**body.model_dump())
    db.add(g)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um grupo com esse nome") from None
    audit(db, who, "grupo_criado", g.name)
    db.commit()
    return {"id": g.id, "name": g.name}


@router.patch("/{gid}")
def update_group(gid: int, body: GroupUpdate, db: Session = Depends(get_db), who: Principal = Depends(manage)) -> dict:
    g = _get(db, gid)
    changes = body.model_dump(exclude_unset=True)
    for k, v in changes.items():
        if k == "name" and not v:
            continue
        setattr(g, k, v)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Já existe um grupo com esse nome") from None
    audit(db, who, "grupo_alterado", f"{g.name}: {changes}")
    db.commit()
    return {"id": g.id, "name": g.name}


@router.delete("/{gid}", status_code=204)
def delete_group(gid: int, db: Session = Depends(get_db), who: Principal = Depends(manage)):
    g = _get(db, gid)
    db.execute(delete(GroupMember).where(GroupMember.group_id == gid))
    audit(db, who, "grupo_excluido", g.name)
    db.delete(g)
    db.commit()


@router.get("/{gid}/members")
def list_members(gid: int, db: Session = Depends(get_db), _: Principal = Depends(current_principal)) -> list[dict]:
    _get(db, gid)
    rows = db.scalars(select(User).join(GroupMember, GroupMember.user_id == User.id)
                      .where(GroupMember.group_id == gid).order_by(User.username))
    return [{"id": u.id, "username": u.username, "display_name": u.display_name, "active": u.active} for u in rows]


@router.post("/{gid}/members")
def add_members(gid: int, body: MembersIn, db: Session = Depends(get_db), who: Principal = Depends(manage)) -> dict:
    g = _get(db, gid)
    ids = set(body.user_ids)
    names = {normalize_username(n) for n in body.usernames if n.strip()}
    found = {}
    if names:
        found = dict(db.execute(select(User.username, User.id).where(User.username.in_(names))).all())
        ids |= set(found.values())
    existing = set(db.scalars(select(GroupMember.user_id).where(GroupMember.group_id == gid)))
    valid = set(db.scalars(select(User.id).where(User.id.in_(ids)))) if ids else set()
    added = valid - existing
    db.add_all(GroupMember(group_id=gid, user_id=uid) for uid in added)
    audit(db, who, "grupo_membros", f"{g.name}: +{len(added)}")
    db.commit()
    return {"added": len(added), "not_found": sorted(names - set(found))}


@router.delete("/{gid}/members/{user_id}", status_code=204)
def remove_member(gid: int, user_id: int, db: Session = Depends(get_db), who: Principal = Depends(manage)):
    g = _get(db, gid)
    db.execute(delete(GroupMember).where(GroupMember.group_id == gid, GroupMember.user_id == user_id))
    audit(db, who, "grupo_membros", f"{g.name}: -{user_id}")
    db.commit()
