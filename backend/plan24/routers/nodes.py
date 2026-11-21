"""Узлы маршрута: состав (операции и их количество на узел), загрузка файлом, положение на карте потока, факт по узлу.

Определение узла правят те, кто правит каталог; факт по узлу вносят бригадир (если все операции узла его участка), РП и администратор.
Подробности про действие факта на операции — в nodes_service."""
from __future__ import annotations

import datetime as _dt
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import audit, nodes_service
from ..db import DB
from ..deps import CATALOG, STAFF, get_or_404, get_today, require
from ..models import NodeFact, NodeFactEffect, Operation, OperationNode, OperationNodeItem, Routing, User
from .refs import _num

router = APIRouter(prefix="/nodes", tags=["nodes"])
Pos = Field(gt=0, le=1_000_000)


class ItemIn(BaseModel):
    operation_id: int
    qty: float = Pos


class NodeIn(BaseModel):
    routing_id: int
    name: str = Field(min_length=1, max_length=120)
    per_item: float = Field(1, gt=0, le=1_000_000)
    items: list[ItemIn] = Field(default_factory=list, max_length=200)


class NodePatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    per_item: Optional[float] = Field(None, gt=0, le=1_000_000)
    items: Optional[list[ItemIn]] = Field(None, max_length=200)


def _out(db: Session, user: User, node: OperationNode) -> dict:
    return next(g for g in nodes_service.groups_payload(db, user.tenant_id, node.routing_id, None) if g["id"] == node.id)


def _check_items(db: Session, user: User, routing_id: int, items: list) -> list:
    seen, ops = set(), {o.id: o for o in db.scalars(select(Operation).where(Operation.tenant_id == user.tenant_id, Operation.routing_id == routing_id))}
    for it in items:
        if it.operation_id not in ops:
            raise HTTPException(422, "Операция не входит в эту версию маршрута")
        if it.operation_id in seen:
            raise HTTPException(422, f"Операция «{ops[it.operation_id].name}» указана в узле дважды")
        seen.add(it.operation_id)
    return items


def _name_taken(db: Session, user: User, routing_id: int, name: str, except_id: Optional[int] = None) -> bool:
    low = name.strip().casefold()                      # сравнение в Python: SQL lower() не понижает регистр кириллицы в SQLite
    rows = db.execute(select(OperationNode.id, OperationNode.name).where(OperationNode.tenant_id == user.tenant_id, OperationNode.routing_id == routing_id))
    return any(i != except_id and n.strip().casefold() == low for i, n in rows)


def _set_items(db: Session, user: User, node: OperationNode, items: list) -> None:
    db.execute(delete(OperationNodeItem).where(OperationNodeItem.node_id == node.id))
    db.flush()
    for it in items:
        db.add(OperationNodeItem(node_id=node.id, operation_id=it.operation_id, tenant_id=user.tenant_id, qty=it.qty))
    db.flush()


@router.post("", status_code=201)
def create_node(body: NodeIn, user: User = Depends(require(*CATALOG)), db: Session = DB):
    r = get_or_404(db, Routing, body.routing_id, user)
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Укажите название узла")
    if _name_taken(db, user, r.id, name):
        raise HTTPException(409, "Узел с таким названием уже есть в этой версии маршрута")
    _check_items(db, user, r.id, body.items)
    n = OperationNode(tenant_id=user.tenant_id, routing_id=r.id, name=name, per_item=body.per_item)
    db.add(n)
    db.flush()
    _set_items(db, user, n, body.items)
    audit.log(db, user, "operation_node", n.id, "create", {"name": name, "items": len(body.items)})
    return _out(db, user, n)


@router.patch("/{nid}")
def update_node(nid: int, body: NodePatch, user: User = Depends(require(*CATALOG)), db: Session = DB):
    n = get_or_404(db, OperationNode, nid, user)
    ch = {}
    if body.name is not None and body.name.strip() != n.name:
        if not body.name.strip():
            raise HTTPException(422, "Укажите название узла")
        if _name_taken(db, user, n.routing_id, body.name, n.id):
            raise HTTPException(409, "Узел с таким названием уже есть в этой версии маршрута")
        ch["name"] = [n.name, body.name.strip()]
        n.name = body.name.strip()
    if body.per_item is not None and body.per_item != n.per_item:
        ch["per_item"] = [n.per_item, body.per_item]
        n.per_item = body.per_item
    if body.items is not None:
        _check_items(db, user, n.routing_id, body.items)
        _set_items(db, user, n, body.items)
        ch["items"] = len(body.items)
    if ch:
        n.version += 1
        audit.log(db, user, "operation_node", n.id, "update", ch)
    return _out(db, user, n)


@router.delete("/{nid}", status_code=204)
def delete_node(nid: int, user: User = Depends(require(*CATALOG)), db: Session = DB):
    n = get_or_404(db, OperationNode, nid, user)
    used = db.scalar(select(func.count()).select_from(NodeFact).where(NodeFact.tenant_id == user.tenant_id, NodeFact.node_id == n.id, NodeFact.deleted_at.is_(None)))
    if used:
        raise HTTPException(409, f"По узлу внесён факт ({used}). Сначала отмените факты по узлу")
    ids = list(db.scalars(select(NodeFact.id).where(NodeFact.node_id == n.id)))
    if ids:
        db.execute(delete(NodeFactEffect).where(NodeFactEffect.node_fact_id.in_(ids)))
        db.execute(delete(NodeFact).where(NodeFact.id.in_(ids)))
    db.execute(delete(OperationNodeItem).where(OperationNodeItem.node_id == n.id))
    audit.log(db, user, "operation_node", n.id, "delete", {"name": n.name})
    db.delete(n)


class PosIn(BaseModel):
    id: int
    x: float = Field(ge=-100000, le=100000)
    y: float = Field(ge=-100000, le=100000)


class LayoutIn(BaseModel):
    positions: list[PosIn] = Field(max_length=500)


@router.put("/layout")
def save_layout(body: LayoutIn, user: User = Depends(require(*CATALOG)), db: Session = DB):
    for p in body.positions:
        n = get_or_404(db, OperationNode, p.id, user)
        n.map_x, n.map_y = p.x, p.y
    return {"saved": len(body.positions)}


# ------------------------------------------------------------------ загрузка состава узлов из файла
class ImportRow(BaseModel):
    node: str = ""
    operation: str = ""
    qty: str = ""
    per_item: str = ""


class ImportIn(BaseModel):
    routing_id: int
    rows: list[ImportRow] = Field(max_length=5000)
    dry_run: bool = False


@router.post("/import")
def import_nodes(body: ImportIn, user: User = Depends(require(*CATALOG)), db: Session = DB):
    """Состав узлов из файла: по строке на операцию узла (Узел, Операция, Количество; необязательно — Узлов на изделие).
    Всё или ничего. Узел из файла получает состав целиком по файлу (прежний состав заменяется); новых узлов создаёт столько, сколько названий."""
    r = get_or_404(db, Routing, body.routing_id, user)
    if not body.rows:
        raise HTTPException(422, "В файле нет строк с узлами")
    ops = {o.name.strip().casefold(): o for o in db.scalars(select(Operation).where(Operation.tenant_id == user.tenant_id, Operation.routing_id == r.id))}
    errors, groups = [], {}
    for i, row in enumerate(body.rows, start=1):
        name, oname = row.node.strip(), row.operation.strip()
        if not name and not oname and not row.qty.strip():
            continue
        if not name:
            errors.append({"row": i, "message": "Не указан узел"})
            continue
        if len(name) > 120:
            errors.append({"row": i, "message": "Название узла длиннее 120 символов"})
            continue
        op = ops.get(oname.casefold())
        if op is None:
            errors.append({"row": i, "message": f"Операции «{oname}» нет в этой версии маршрута" if oname else "Не указана операция"})
            continue
        try:
            qty, per = _num(row.qty), _num(row.per_item)
        except ValueError:
            errors.append({"row": i, "message": "Количество и «узлов на изделие» должны быть числами"})
            continue
        if qty is None or qty <= 0 or qty > 1_000_000:
            errors.append({"row": i, "message": "Количество операции в узле должно быть больше нуля"})
            continue
        if per is not None and (per <= 0 or per > 1_000_000):
            errors.append({"row": i, "message": "«Узлов на изделие» должно быть больше нуля"})
            continue
        g = groups.setdefault(name.casefold(), {"name": name, "per_item": per, "items": {}})
        if per is not None:
            if g["per_item"] is not None and abs(g["per_item"] - per) > 1e-9:
                errors.append({"row": i, "message": f"У узла «{name}» «узлов на изделие» указано по-разному"})
                continue
            g["per_item"] = per
        if op.id in g["items"]:
            errors.append({"row": i, "message": f"Операция «{op.name}» повторяется в узле «{name}»"})
            continue
        g["items"][op.id] = qty
    if not groups and not errors:
        errors.append({"row": 1, "message": "В файле нет строк с узлами"})
    existing = {n.name.strip().casefold(): n for n in db.scalars(select(OperationNode).where(OperationNode.tenant_id == user.tenant_id, OperationNode.routing_id == r.id))}
    created = sum(1 for k in groups if k not in existing)
    updated = len(groups) - created
    if errors or body.dry_run:
        return {"errors": errors, "created": created, "updated": updated, "dry_run": body.dry_run}
    for k, g in groups.items():
        n = existing.get(k)
        if n is None:
            n = OperationNode(tenant_id=user.tenant_id, routing_id=r.id, name=g["name"], per_item=g["per_item"] or 1.0)
            db.add(n)
            db.flush()
        else:
            if g["per_item"] is not None:
                n.per_item = g["per_item"]
            n.version += 1
        _set_items(db, user, n, [ItemIn(operation_id=op_id, qty=q) for op_id, q in g["items"].items()])
    audit.log(db, user, "routing", r.id, "import_nodes", {"created": created, "updated": updated})
    return {"errors": [], "created": created, "updated": updated, "dry_run": False}


# ------------------------------------------------------------------ факт по узлу
class NodeFactIn(BaseModel):
    order_line_id: int
    fact_date: _dt.date
    qty: float = Field(ge=0, le=10_000_000)
    note: str = Field("", max_length=400)


@router.post("/{nid}/fact")
def enter_fact(nid: int, body: NodeFactIn, user: User = Depends(require(*STAFF)), db: Session = DB, today: _dt.date = Depends(get_today)):
    """Сделано K узлов за день: операции узла отмечаются выполненными на нужное количество (если по операции уже сделано больше — не трогаем)."""
    return nodes_service.enter(db, user, order_line_id=body.order_line_id, node_id=nid, fact_date=body.fact_date, qty=body.qty, today=today, note=body.note)


@router.delete("/facts/{fid}")
def cancel_fact(fid: int, user: User = Depends(require(*STAFF)), db: Session = DB):
    """Отменить факт по узлу: снимается только то, что он добавил в операции."""
    return nodes_service.remove(db, user, fid)
