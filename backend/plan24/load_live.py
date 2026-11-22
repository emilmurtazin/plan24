"""Загрузка исполнитель × день «на лету»: из текущих строк плана, снимков плана на прошедшие дни и фактов.

Раньше загрузка читалась из снимка, сохранённого при перепланировании, и не менялась после ручных правок («План на день», «Назначение»,
закрепления), внесения факта или смены работника. Теперь считается по данным на момент запроса; перепланирование для этого не нужно.
Формат ответа тот же, что у planner.reports.load_matrix: доли рабочего дня по работникам и датам.
  план до сегодня включительно — снимки плана (DayPlanSnapshot), после сегодня — строки активного плана (PlanItem);
  факт — внесённые факты работников; ёмкость дня = норма операции × производительность работника × эффективность его участка."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import DayPlanSnapshot, Fact, Operation, Plan, PlanItem, PlannerSettings, Worker, WorkCenter

HISTORY_DAYS = 120          # глубина истории факта и плана в отчёте


def _eff_of(db: Session, tenant_id: int):
    st = db.get(PlannerSettings, tenant_id)
    base = (st.efficiency if st else 1.0) or 1.0
    own = {c.id: c.efficiency for c in db.scalars(select(WorkCenter).where(WorkCenter.tenant_id == tenant_id)) if c.efficiency}
    return lambda w: own.get(w.work_center_id, base)


def build(db: Session, tenant_id: int, plan: Plan, today: date) -> dict:
    ops = {o.id: o for o in db.scalars(select(Operation).where(Operation.tenant_id == tenant_id))}
    workers = {w.id: w for w in db.scalars(select(Worker).where(Worker.tenant_id == tenant_id))}
    eff = _eff_of(db, tenant_id)
    since = today - timedelta(days=HISTORY_DAYS)
    plan_data: dict = defaultdict(float)
    fact_data: dict = defaultdict(float)

    def cap(op_id, w):
        op = ops.get(op_id)
        return (op.norm_per_day * (w.perf or 1.0) * eff(w)) if op and w else 0.0

    for s in db.scalars(select(DayPlanSnapshot).where(DayPlanSnapshot.tenant_id == tenant_id, DayPlanSnapshot.plan_date <= today,
                                                       DayPlanSnapshot.plan_date >= since)):
        w, c = workers.get(s.worker_id), None
        c = cap(s.operation_id, w)
        if c and s.qty > 0:
            plan_data[(s.plan_date, w.id)] += s.qty / c
    for it in db.scalars(select(PlanItem).where(PlanItem.plan_id == plan.id, PlanItem.plan_date > today, PlanItem.qty > 0)):
        w = workers.get(it.worker_id)
        c = cap(it.operation_id, w)
        if c:
            plan_data[(it.plan_date, w.id)] += it.qty / c
    for f in db.scalars(select(Fact).where(Fact.tenant_id == tenant_id, Fact.deleted_at.is_(None), Fact.worker_id.is_not(None),
                                           Fact.fact_date >= since, Fact.fact_date <= today, Fact.qty > 0)):
        w = workers.get(f.worker_id)
        c = cap(f.operation_id, w)
        if c:
            fact_data[(f.fact_date, w.id)] += f.qty / c

    stored = plan.summary.get("load", {}) if plan.summary else {}
    dates = {date.fromisoformat(d) for d in (plan.summary or {}).get("work_days", [])} | {d for d, _ in plan_data} | {d for d, _ in fact_data}
    dates = sorted(d for d in dates if d >= since)
    with_data = {wid for _, wid in plan_data} | {wid for _, wid in fact_data}
    stored_names = list(stored.get("workers", []))
    by_name = {w.name: w for w in workers.values()}
    names = [n for n in stored_names if n in by_name]
    seen = set(names)
    for w in sorted(workers.values(), key=lambda x: x.name):                 # включённые в автопланирование и все, у кого есть данные
        if w.name not in seen and ((w.status == "available" and w.auto_plan) or w.id in with_data):
            names.append(w.name)
            seen.add(w.name)

    plan_m, fact_m, dev_m = {}, {}, {}
    r2 = lambda x: round(x + 0.0, 2)
    for n in names:
        wid = by_name[n].id
        plan_m[n], fact_m[n], dev_m[n] = {}, {}, {}
        for d in dates:
            p, f = plan_data.get((d, wid), 0.0), fact_data.get((d, wid), 0.0)
            if p > 0:
                plan_m[n][d.isoformat()] = r2(p)
            if f > 0:
                fact_m[n][d.isoformat()] = r2(f)
            if (p > 0 or f > 0) and d <= today:
                dev_m[n][d.isoformat()] = r2(f - p)
    return {"dates": [d.isoformat() for d in dates], "workers": names, "plan": plan_m, "fact": fact_m, "deviation": dev_m, "today": today.isoformat(),
            "worker_info": {n: {"id": by_name[n].id, "work_center_id": by_name[n].work_center_id} for n in names}, "live": True}
