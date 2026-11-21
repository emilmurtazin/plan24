"""Узлы маршрута: факт по узлу отмечает выполненными входящие в него операции.

Узел — группа операций версии маршрута с количеством каждой на один узел. Факт «сделано K узлов» ставит «пол» для каждой операции:
покрытие операции узлами = Σ(выполнено узлов × количество операции в узле) по всем узлам, где она есть. Если по операции уже выполнено
не меньше покрытия, её факт не трогаем; если меньше — добавляем разницу фактом «на заказ» за дату факта по узлу. Больше потребности операции
по заказу не отмечаем. Добавленное запоминается (NodeFactEffect), поэтому замена или отмена факта по узлу снимает только его вклад."""
from __future__ import annotations

import math
from datetime import date
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import audit
from .deps import get_or_404
from .models import (Fact, NodeFact, NodeFactEffect, Operation, OperationNode, OperationNodeItem, OrderLine, OrderLineOperation, utcnow)

EPS = 1e-9


def _deny(code: int, msg: str):
    raise HTTPException(code, msg)


def _g(v: float) -> str:
    return f"{v:g}"


def required_nodes(ol: OrderLine, node: OperationNode) -> int:
    return math.ceil(ol.qty * node.per_item - EPS)


def node_items(db: Session, node_id: int) -> list:
    """[(строка состава, операция)] в порядке операций маршрута."""
    q = (select(OperationNodeItem, Operation).join(Operation, Operation.id == OperationNodeItem.operation_id)
         .where(OperationNodeItem.node_id == node_id).order_by(Operation.sequence, Operation.id))
    return list(db.execute(q).all())


def node_totals(db: Session, tenant_id: int, order_line_id: int) -> dict:
    return {nid: q for nid, q in db.execute(select(NodeFact.node_id, func.coalesce(func.sum(NodeFact.qty), 0.0)).where(
        NodeFact.tenant_id == tenant_id, NodeFact.order_line_id == order_line_id, NodeFact.deleted_at.is_(None)).group_by(NodeFact.node_id))}


def _centers(db: Session, tenant_id: int, ol_id: int, op_id: int) -> list:
    return list(db.scalars(select(OrderLineOperation.work_center_id).where(
        OrderLineOperation.tenant_id == tenant_id, OrderLineOperation.order_line_id == ol_id, OrderLineOperation.operation_id == op_id)))


def _revert(db: Session, nf: NodeFact) -> int:
    """Снять с фактов операций то, что добавил факт по узлу."""
    n = 0
    for e in list(db.scalars(select(NodeFactEffect).where(NodeFactEffect.node_fact_id == nf.id))):
        f = db.get(Fact, e.fact_id)
        if f is not None and f.deleted_at is None:
            f.qty = max(0.0, f.qty - e.delta)
            if e.created_new and f.qty <= EPS:
                f.deleted_at = utcnow()
            n += 1
        db.delete(e)
    db.flush()
    return n


def _apply(db: Session, actor, nf: NodeFact, node: OperationNode, ol: OrderLine) -> list:
    """Довести факты операций узла до «пола» покрытия. → [{operation_id, name, unit, added, capped}] по операциям состава."""
    t = actor.tenant_id
    totals = node_totals(db, t, ol.id)
    out = []
    for item, op in node_items(db, node.id):
        cover = sum(totals.get(n_id, 0.0) * q for n_id, q in db.execute(select(OperationNodeItem.node_id, OperationNodeItem.qty).where(
            OperationNodeItem.tenant_id == t, OperationNodeItem.operation_id == op.id)))
        required = math.ceil(ol.qty * op.per_item - EPS)
        done = db.scalar(select(func.coalesce(func.sum(Fact.qty), 0.0)).where(
            Fact.tenant_id == t, Fact.order_line_id == ol.id, Fact.operation_id == op.id, Fact.deleted_at.is_(None))) or 0.0
        target = min(cover, required)
        delta = target - done
        row = {"operation_id": op.id, "name": op.name, "unit": op.unit, "added": 0.0, "capped": cover > required + EPS, "done": done, "cover": cover}
        if delta > EPS:
            dist = _centers(db, t, ol.id, op.id)
            wc = dist[0] if len(dist) == 1 else None
            key = (Fact.tenant_id == t, Fact.fact_date == nf.fact_date, Fact.order_line_id == ol.id, Fact.operation_id == op.id,
                   Fact.worker_id.is_(None), Fact.work_center_id.is_(None) if wc is None else Fact.work_center_id == wc)
            f = db.scalar(select(Fact).where(*key))
            if f is None:
                f = Fact(tenant_id=t, fact_date=nf.fact_date, order_line_id=ol.id, operation_id=op.id, worker_id=None, work_center_id=wc,
                         qty=delta, source="node", note=f"Узел «{node.name}»"[:400], entered_by=actor.id, status="confirmed",
                         confirmed_by=actor.id, confirmed_at=utcnow())
                db.add(f)
                created = True
            elif f.deleted_at is not None:
                f.qty, f.deleted_at, f.source, f.note = delta, None, "node", f"Узел «{node.name}»"[:400]
                f.entered_by, f.status, f.confirmed_by, f.confirmed_at = actor.id, "confirmed", actor.id, utcnow()
                created = True
            else:
                f.qty += delta
                created = False
            db.flush()
            db.add(NodeFactEffect(node_fact_id=nf.id, operation_id=op.id, tenant_id=t, fact_id=f.id, delta=delta, created_new=created))
            audit.log(db, actor, "fact", f.id, "node_effect", {"node": node.name, "node_fact_id": nf.id, "delta": delta, "operation_id": op.id})
            row["added"] = delta
            row["done"] = done + delta
        out.append(row)
    db.flush()
    return out


def enter(db: Session, actor, *, order_line_id: int, node_id: int, fact_date: date, qty: float, today: date, note: str = "") -> dict:
    """Факт по узлу за день. Повторный ввод за тот же день заменяет значение (вклад прежнего снимается, новый применяется)."""
    if actor.role not in ("owner", "manager", "foreman"):
        _deny(403, "Недостаточно прав")
    if fact_date > today:
        _deny(422, "Факт на будущую дату вносить нельзя")
    ol = get_or_404(db, OrderLine, order_line_id, actor)
    if ol.status in ("draft", "cancelled"):
        _deny(422, "По этой позиции факт вносить нельзя (черновик или отменена)")
    node = get_or_404(db, OperationNode, node_id, actor)
    if node.routing_id != ol.routing_id:
        _deny(422, "Этот узел не относится к маршруту позиции")
    items = node_items(db, node.id)
    if not items:
        _deny(422, "В узле нет операций — добавьте состав узла")
    if actor.role == "foreman":
        for _, op in items:
            if actor.work_center_id is None or actor.work_center_id not in _centers(db, actor.tenant_id, ol.id, op.id):
                _deny(403, f"Операция «{op.name}» не относится к вашему участку: факт по узлу целиком вносит руководитель")
    other = db.scalar(select(func.coalesce(func.sum(NodeFact.qty), 0.0)).where(
        NodeFact.tenant_id == actor.tenant_id, NodeFact.order_line_id == ol.id, NodeFact.node_id == node.id, NodeFact.deleted_at.is_(None),
        NodeFact.fact_date != fact_date)) or 0.0
    required = required_nodes(ol, node)
    if not (note or "").strip() and other + qty > required + EPS:
        _deny(422, f"Выполнено узлов больше, чем нужно по заказу (нужно {_g(required)}, с этим фактом будет {_g(other + qty)}) — укажите комментарий")
    nf = db.scalar(select(NodeFact).where(NodeFact.tenant_id == actor.tenant_id, NodeFact.order_line_id == ol.id,
                                          NodeFact.node_id == node.id, NodeFact.fact_date == fact_date))
    old = None
    if nf is not None:
        if nf.deleted_at is None:
            old = nf.qty
            _revert(db, nf)
        nf.qty, nf.deleted_at = qty, None
    else:
        nf = NodeFact(tenant_id=actor.tenant_id, order_line_id=ol.id, node_id=node.id, fact_date=fact_date, qty=qty)
        db.add(nf)
    nf.note, nf.entered_by = note or "", actor.id
    db.flush()
    effects = _apply(db, actor, nf, node, ol)
    audit.log(db, actor, "node_fact", nf.id, "update" if old is not None else "create",
              {"qty": [old, qty], "node": node.name, "order_line_id": ol.id, "date": fact_date, "effects": [(e["operation_id"], e["added"]) for e in effects]})
    return {"id": nf.id, "node_id": node.id, "date": fact_date.isoformat(), "qty": qty, "replaced": old is not None, "previous_qty": old,
            "operations": effects, "capped": [e["name"] for e in effects if e["capped"]]}


def remove(db: Session, actor, node_fact_id: int) -> dict:
    if actor.role not in ("owner", "manager", "foreman"):
        _deny(403, "Недостаточно прав")
    nf = get_or_404(db, NodeFact, node_fact_id, actor)
    if actor.role == "foreman":
        for _, op in node_items(db, nf.node_id):
            if actor.work_center_id is None or actor.work_center_id not in _centers(db, actor.tenant_id, nf.order_line_id, op.id):
                _deny(403, "Факт по узлу, затрагивающий другие участки, отменяет руководитель")
    n = _revert(db, nf)
    nf.deleted_at = utcnow()
    audit.log(db, actor, "node_fact", nf.id, "delete", {"qty": nf.qty, "node_id": nf.node_id, "reverted_operations": n})
    return {"reverted_operations": n}


def groups_payload(db: Session, tenant_id: int, routing_id: int, ol: Optional[OrderLine]) -> list:
    """Узлы версии маршрута для карты потока: состав, а с позицией заказа — ещё нужное/выполненное и последние факты по узлу."""
    nodes = list(db.scalars(select(OperationNode).where(OperationNode.tenant_id == tenant_id, OperationNode.routing_id == routing_id)
                            .order_by(OperationNode.name)))
    if not nodes:
        return []
    ops = {o.id: o for o in db.scalars(select(Operation).where(Operation.tenant_id == tenant_id, Operation.routing_id == routing_id))}
    items: dict = {}
    for it in db.scalars(select(OperationNodeItem).where(OperationNodeItem.tenant_id == tenant_id, OperationNodeItem.node_id.in_([n.id for n in nodes]))):
        if it.operation_id in ops:
            items.setdefault(it.node_id, []).append(it)
    totals, recent, done_op = {}, {}, {}
    if ol is not None:
        totals = node_totals(db, tenant_id, ol.id)
        for nf in db.scalars(select(NodeFact).where(NodeFact.tenant_id == tenant_id, NodeFact.order_line_id == ol.id, NodeFact.deleted_at.is_(None))
                             .order_by(NodeFact.fact_date.desc(), NodeFact.id.desc())):
            if len(recent.setdefault(nf.node_id, [])) < 8:
                recent[nf.node_id].append({"id": nf.id, "date": nf.fact_date.isoformat(), "qty": nf.qty, "note": nf.note})
        done_op = {o: q for o, q in db.execute(select(Fact.operation_id, func.sum(Fact.qty)).where(
            Fact.tenant_id == tenant_id, Fact.order_line_id == ol.id, Fact.deleted_at.is_(None)).group_by(Fact.operation_id))}
    out = []
    for n in nodes:
        rows = sorted(items.get(n.id, []), key=lambda i: (ops[i.operation_id].sequence, ops[i.operation_id].id))
        g = {"id": n.id, "name": n.name, "per_item": n.per_item, "x": n.map_x, "y": n.map_y, "version": n.version,
             "items": [{"operation_id": i.operation_id, "name": ops[i.operation_id].name, "unit": ops[i.operation_id].unit, "qty": i.qty} for i in rows]}
        if ol is not None:
            need = required_nodes(ol, n)
            done = totals.get(n.id, 0.0)
            g.update({"required": need, "done": min(done, need) if need else 0.0, "done_raw": done, "pct": round(min(done / need, 1.0) * 100, 1) if need else 100.0,
                      "facts": recent.get(n.id, [])})
            for row in g["items"]:
                op = ops[row["operation_id"]]
                row.update({"need_total": round(need * row["qty"], 3), "op_required": math.ceil(ol.qty * op.per_item - EPS),
                            "op_done": done_op.get(op.id, 0.0)})
        out.append(g)
    return out


def drop_for_routings(db: Session, tenant_id: int, routing_ids: list) -> None:
    """Перед удалением версий маршрута: стереть их узлы вместе с составом и фактами по узлам."""
    if not routing_ids:
        return
    nids = list(db.scalars(select(OperationNode.id).where(OperationNode.tenant_id == tenant_id, OperationNode.routing_id.in_(routing_ids))))
    if not nids:
        return
    fids = list(db.scalars(select(NodeFact.id).where(NodeFact.node_id.in_(nids))))
    if fids:
        db.execute(delete(NodeFactEffect).where(NodeFactEffect.node_fact_id.in_(fids)))
        db.execute(delete(NodeFact).where(NodeFact.id.in_(fids)))
    db.execute(delete(OperationNodeItem).where(OperationNodeItem.node_id.in_(nids)))
    db.execute(delete(OperationNode).where(OperationNode.id.in_(nids)))


def copy_nodes(db: Session, tenant_id: int, src_routing_id: int, dst_routing_id: int) -> int:
    """Новая версия маршрута получает те же узлы (операции сопоставляются по названию)."""
    new_ops = {o.name: o.id for o in db.scalars(select(Operation).where(Operation.tenant_id == tenant_id, Operation.routing_id == dst_routing_id))}
    old_names = {o.id: o.name for o in db.scalars(select(Operation).where(Operation.tenant_id == tenant_id, Operation.routing_id == src_routing_id))}
    n = 0
    for node in list(db.scalars(select(OperationNode).where(OperationNode.tenant_id == tenant_id, OperationNode.routing_id == src_routing_id))):
        c = OperationNode(tenant_id=tenant_id, routing_id=dst_routing_id, name=node.name, per_item=node.per_item, map_x=node.map_x, map_y=node.map_y)
        db.add(c)
        db.flush()
        for it in db.scalars(select(OperationNodeItem).where(OperationNodeItem.node_id == node.id)):
            nid = new_ops.get(old_names.get(it.operation_id))
            if nid:
                db.add(OperationNodeItem(node_id=c.id, operation_id=nid, tenant_id=tenant_id, qty=it.qty))
        n += 1
    db.flush()
    return n
