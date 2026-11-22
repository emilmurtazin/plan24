"""Станки (оборудование) участков: справочник и допуск работников. Бригадир ведёт станки своего участка.
Планировщик станки пока не учитывает — это учёт оборудования и того, кто к нему допущен."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import audit
from ..db import DB
from ..deps import READERS, STAFF, get_or_404, require, scoped
from ..models import Machine, User, Worker, WorkerMachine, WorkCenter
from .crud import make_crud

router = APIRouter(tags=["machines"])
STATUS = "^(available|unavailable)$"


class MachineIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    work_center_id: Optional[int] = None
    status: str = Field("available", pattern=STATUS)
    note: str = Field("", max_length=400)


class MachinePatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    work_center_id: Optional[int] = None
    status: Optional[str] = Field(None, pattern=STATUS)
    note: Optional[str] = Field(None, max_length=400)
    version: Optional[int] = None


def _own_center(user: User) -> int:
    if user.work_center_id is None:
        raise HTTPException(403, "Вам не назначен участок — обратитесь к администратору")
    return user.work_center_id


def _scope(user, q):
    return q.where(Machine.work_center_id == _own_center(user)) if user.role == "foreman" else q


def _check(user, m):
    if user.role == "foreman" and m.work_center_id != _own_center(user):
        raise HTTPException(404, "Не найдено")


def _create(db, user, data):
    data["name"] = data["name"].strip()
    if user.role == "foreman":
        if data.get("work_center_id") not in (None, _own_center(user)):
            raise HTTPException(403, "Бригадир добавляет станки только на свой участок")
        data["work_center_id"] = _own_center(user)
    return data


def _update(db, user, obj, data):
    if "name" in data and data["name"] is not None:
        data["name"] = data["name"].strip()
    if user.role == "foreman" and "work_center_id" in data and data["work_center_id"] != obj.work_center_id:
        raise HTTPException(403, "Перенести станок на другой участок может руководитель проекта или администратор")
    return data


def _before_delete(db, user, obj):
    db.execute(delete(WorkerMachine).where(WorkerMachine.tenant_id == user.tenant_id, WorkerMachine.machine_id == obj.id))


make_crud(router, "/machines", Machine, MachineIn, MachinePatch, "machine", fk={"work_center_id": WorkCenter}, read_roles=READERS, write_roles=STAFF,
          row_scope=_scope, row_check=_check, before_create=_create, before_update=_update, before_delete=_before_delete, order_by=Machine.name)


@router.get("/machines-access")
def access_map(user: User = Depends(require(*READERS)), db: Session = DB):
    """Допуски: {станок: [работники]} по видимым станкам."""
    ids = [m.id for m in db.scalars(_scope(user, scoped(Machine, user)))]
    out: dict = {i: [] for i in ids}
    for wm in db.scalars(select(WorkerMachine).where(WorkerMachine.tenant_id == user.tenant_id, WorkerMachine.machine_id.in_(ids or [0]))):
        out[wm.machine_id].append(wm.worker_id)
    return {"access": {str(k): sorted(v) for k, v in out.items()}}


class AccessIn(BaseModel):
    worker_ids: list[int] = Field(default_factory=list, max_length=500)


@router.put("/machines/{mid}/workers")
def set_access(mid: int, body: AccessIn, user: User = Depends(require(*STAFF)), db: Session = DB):
    """Кто допущен к станку (список заменяется целиком). Бригадир — только работники своего участка."""
    m = get_or_404(db, Machine, mid, user)
    _check(user, m)
    ids = list(dict.fromkeys(body.worker_ids))
    ws = {w.id: w for w in db.scalars(scoped(Worker, user).where(Worker.id.in_(ids or [0])))}
    for i in ids:
        if i not in ws:
            raise HTTPException(404, "Работник не найден")
        if user.role == "foreman" and ws[i].work_center_id != _own_center(user):
            raise HTTPException(404, "Работник не найден")
    keep_hidden = []
    if user.role == "foreman":              # допуски работников других участков бригадир не трогает
        own = {w.id for w in db.scalars(scoped(Worker, user).where(Worker.work_center_id == _own_center(user)))}
        keep_hidden = [wm.worker_id for wm in db.scalars(select(WorkerMachine).where(WorkerMachine.machine_id == m.id)) if wm.worker_id not in own]
        db.execute(delete(WorkerMachine).where(WorkerMachine.machine_id == m.id, WorkerMachine.worker_id.in_(own or [0])))
    else:
        db.execute(delete(WorkerMachine).where(WorkerMachine.machine_id == m.id))
    db.flush()
    for i in ids:
        db.add(WorkerMachine(worker_id=i, machine_id=m.id, tenant_id=user.tenant_id))
    audit.log(db, user, "machine", m.id, "access", {"worker_ids": ids})
    db.flush()
    return {"worker_ids": sorted(set(ids) | set(keep_hidden))}
