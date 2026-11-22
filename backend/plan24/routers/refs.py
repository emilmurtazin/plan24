"""Справочники и данные модуля «Производство»: участки, исполнители, отпуска, праздники, причины,
проекты, изделия + маршруты (версии), позиции заказов, допуски, настройки планировщика, журнал."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, object_session

from .. import audit, distribution, names, nodes_service, order_cleanup
from ..db import DB
from ..deps import ALL, CATALOG, MANAGERS, READERS, STAFF, get_or_404, require, scoped
from ..models import (MAX_QUAL_LEVELS, AuditLog, WorkerMachine, OperationAssignee, OrderLineOperation, Fact, FactReason, Holiday, Operation, OrderLine, PlannerSettings, Product, Project,
                      Routing, User, WorkCenter, Worker, WorkerAbsence, WorkerOrderLine)
from .crud import make_crud, row

router = APIRouter(tags=["refs"])
Pos = Field(gt=0)


# ------------------------------------------------------------------ простые справочники
class NameIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)


class NamePatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=160)
    version: Optional[int] = None


class CenterIn(BaseModel):
    """Участок и его настройки планирования; пустое значение — действует общее из «Настройки планирования»."""
    name: str = Field(min_length=1, max_length=160)
    efficiency: Optional[float] = Field(None, gt=0, le=1.5)
    max_workers_per_op: Optional[int] = Field(None, ge=1, le=50)
    today_load_threshold: Optional[float] = Field(None, ge=0, le=1)
    min_start_share: Optional[float] = Field(None, ge=0.1, le=1)


class CenterPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=160)
    efficiency: Optional[float] = Field(None, gt=0, le=1.5)
    max_workers_per_op: Optional[int] = Field(None, ge=1, le=50)
    today_load_threshold: Optional[float] = Field(None, ge=0, le=1)
    min_start_share: Optional[float] = Field(None, ge=0.1, le=1)
    version: Optional[int] = None


make_crud(router, "/work-centers", WorkCenter, CenterIn, CenterPatch, "work_center")


class ReasonIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    work_center_id: Optional[int] = None          # участок причины; пусто — общая причина (для всех участков)


class ReasonPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=160)
    work_center_id: Optional[int] = None
    version: Optional[int] = None


def _reason_unique(db, user, name: str, center: Optional[int], skip_id: Optional[int] = None):
    key = name.strip().casefold()                       # сравнение в Python: lower() в SQLite не знает кириллицы
    for r in db.scalars(scoped(FactReason, user)):
        if r.id != skip_id and r.work_center_id == center and r.name.strip().casefold() == key:
            raise HTTPException(409, "У этого участка уже есть такая причина" if center else "Такая общая причина уже есть")


def _reason_before_create(db, user, data):
    data["name"] = data["name"].strip()
    _reason_unique(db, user, data["name"], data.get("work_center_id"))


def _reason_before_update(db, user, obj, data):
    name = (data.get("name") or obj.name).strip()
    center = data["work_center_id"] if "work_center_id" in data else obj.work_center_id
    if "name" in data:
        data["name"] = name
    _reason_unique(db, user, name, center, obj.id)


# причины нужны и сборщику при вводе факта; у каждого участка — свои (work_center_id), без участка — общие
make_crud(router, "/fact-reasons", FactReason, ReasonIn, ReasonPatch, "fact_reason", read_roles=ALL, fk={"work_center_id": WorkCenter},
          before_create=_reason_before_create, before_update=_reason_before_update)


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    customer: str = ""


class ProjectPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=160)
    customer: Optional[str] = None
    version: Optional[int] = None


def _project_before_delete(db, user, obj):
    order_cleanup.purge_dead_for(db, user.tenant_id, OrderLine.project_id, obj.id, "проект")


make_crud(router, "/projects", Project, ProjectIn, ProjectPatch, "project", before_delete=_project_before_delete)


class WorkerIn(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)      # для совместимости: «Имя Фамилия» одной строкой; лучше first_name + last_name
    first_name: Optional[str] = Field(None, max_length=100)
    last_name: Optional[str] = Field(None, max_length=100)
    work_center_id: Optional[int] = None
    perf: float = Field(1.0, gt=0, le=10)
    skill: float = Field(1, gt=0, le=10)
    status: str = Field("available", pattern="^(available|unavailable)$")
    auto_plan: bool = True                 # участвует в автопланировании (временному работнику из «Плана на день» — нет)
    is_temporary: bool = False


class WorkerPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    first_name: Optional[str] = Field(None, max_length=100)
    last_name: Optional[str] = Field(None, max_length=100)
    work_center_id: Optional[int] = None
    perf: Optional[float] = Field(None, gt=0, le=10)
    skill: Optional[float] = Field(None, gt=0, le=10)
    status: Optional[str] = Field(None, pattern="^(available|unavailable)$")
    auto_plan: Optional[bool] = None
    is_temporary: Optional[bool] = None
    version: Optional[int] = None


def _worker_level_create(db, user, data):
    check_level(db, user, data.get("skill"), "Квалификация работника")


def _worker_level_update(db, user, obj, data):
    check_level(db, user, data.get("skill"), "Квалификация работника")


def _own_center(user):
    """Бригадир (руководитель участка) работает только с работниками своего участка; без участка — ни с кем."""
    if user.work_center_id is None:
        raise HTTPException(403, "Вам не назначен участок — обратитесь к администратору")
    return user.work_center_id


def _worker_scope(user, q):
    return q.where(Worker.work_center_id == _own_center(user)) if user.role == "foreman" else q


def _worker_check(user, w):
    if user.role == "foreman" and w.work_center_id != _own_center(user):
        raise HTTPException(404, "Не найдено")               # чужой участок для бригадира — как будто записи нет


def _worker_names_create(data):
    first, last, full = names.resolve(data.get("first_name"), data.get("last_name"), data.get("name"))
    if len(full) > 120:
        raise HTTPException(422, "Имя и фамилия вместе длиннее 120 символов")
    data["first_name"], data["last_name"], data["name"] = first, last, full


def _worker_names_update(obj, data):
    """Имя и фамилия меняются раздельно; полное имя пересобирается. Старый клиент может прислать одно поле name."""
    if "first_name" in data or "last_name" in data:
        first = (data.get("first_name", obj.first_name) or "").strip()
        last = (data.get("last_name", obj.last_name) or "").strip()
        if not first:
            raise HTTPException(422, "Укажите имя")
        if not last and obj.last_name:                       # у прежних записей из одного слова фамилии нет — их можно не заполнять
            raise HTTPException(422, "Укажите фамилию")
    elif "name" in data and data["name"] is not None:
        first, last = names.split_name(data["name"])
    else:
        data.pop("first_name", None), data.pop("last_name", None), data.pop("name", None)
        return
    full = names.full_name(first, last)
    if len(full) > 120:
        raise HTTPException(422, "Имя и фамилия вместе длиннее 120 символов")
    data["first_name"], data["last_name"], data["name"] = first, last, full


def _worker_create(db, user, data):
    _worker_names_create(data)
    _worker_level_create(db, user, data)
    if user.role == "foreman":
        center = _own_center(user)
        if data.get("work_center_id") not in (None, center):
            raise HTTPException(403, "Бригадир добавляет работников только на свой участок")
        data["work_center_id"] = center                        # новый работник сразу на участке бригадира
    return data


def _worker_update(db, user, obj, data):
    _worker_names_update(obj, data)
    _worker_level_update(db, user, obj, data)
    if user.role == "foreman" and "work_center_id" in data and data["work_center_id"] != obj.work_center_id:
        raise HTTPException(403, "Перевести работника на другой участок может руководитель проекта или администратор")
    return data


# работники: руководители — все, бригадир — полный доступ к работникам своего участка (создание, правка, удаление, допуски, отсутствия);
# перевести работника на другой участок бригадир не может — это право руководителя проекта
def _worker_before_delete(db, user, obj):
    """Удаляемый работник исчезает из назначенных исполнителей операций (ссылка не должна мешать удалению)."""
    db.execute(delete(OperationAssignee).where(OperationAssignee.tenant_id == user.tenant_id, OperationAssignee.worker_id == obj.id))
    db.execute(delete(WorkerMachine).where(WorkerMachine.tenant_id == user.tenant_id, WorkerMachine.worker_id == obj.id))


make_crud(router, "/workers", Worker, WorkerIn, WorkerPatch, "worker", fk={"work_center_id": WorkCenter},
          read_roles=READERS, write_roles=STAFF, row_scope=_worker_scope, row_check=_worker_check,
          before_create=_worker_create, before_update=_worker_update, before_delete=_worker_before_delete)


class BulkChanges(BaseModel):
    """Что менять выбранным работникам: передаются только нужные поля (work_center_id: null — снять с участка)."""
    auto_plan: Optional[bool] = None
    status: Optional[str] = Field(None, pattern="^(available|unavailable)$")
    skill: Optional[float] = Field(None, gt=0, le=10)
    perf: Optional[float] = Field(None, gt=0, le=10)
    work_center_id: Optional[int] = None


class BulkIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)
    changes: BulkChanges


@router.post("/workers/bulk")
def workers_bulk(body: BulkIn, user: User = Depends(require(*STAFF)), db: Session = DB):
    """Одна настройка — сразу нескольким выбранным работникам (участие в автопланировании, статус, квалификация, производительность, участок).
    Всё или ничего. Бригадир — только работники своего участка и без смены участка. Автопланирование и участок влияют на план после перепланирования."""
    ch = body.changes.model_dump(exclude_unset=True)
    if not ch:
        raise HTTPException(422, "Выберите, что изменить")
    if user.role == "foreman" and "work_center_id" in ch:
        raise HTTPException(403, "Перевести работников на другой участок может руководитель проекта или администратор")
    if "skill" in ch:
        check_level(db, user, ch["skill"], "Квалификация работника")
    if ch.get("work_center_id") is not None:
        get_or_404(db, WorkCenter, ch["work_center_id"], user)
    for k in ("auto_plan", "status", "skill", "perf"):
        if k in ch and ch[k] is None:
            raise HTTPException(422, "Значение не может быть пустым")
    ids = list(dict.fromkeys(body.ids))
    ws = {w.id: w for w in db.scalars(scoped(Worker, user).where(Worker.id.in_(ids)))}
    for i in ids:
        if i not in ws:
            raise HTTPException(404, "Работник не найден")
        _worker_check(user, ws[i])
    changed = 0
    for i in ids:
        w, diff = ws[i], {}
        for k, v in ch.items():
            if getattr(w, k) != v:
                diff[k] = [getattr(w, k), v]
                setattr(w, k, v)
        if diff:
            w.version = (w.version or 1) + 1
            changed += 1
            audit.log(db, user, "worker", w.id, "update", {**diff, "bulk": True})
    db.flush()
    return {"selected": len(ids), "updated": changed, "unchanged": len(ids) - changed,
            "replan_needed": changed > 0 and bool({"auto_plan", "status", "work_center_id", "skill", "perf"} & set(ch))}


class AbsenceIn(BaseModel):
    worker_id: int
    date_from: date
    date_to: date
    reason: str = ""

    @model_validator(mode="after")
    def _order(self):
        if self.date_to < self.date_from:
            raise ValueError("Дата окончания раньше даты начала")
        return self


class AbsencePatch(BaseModel):
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    reason: Optional[str] = None
    version: Optional[int] = None


def _absence_scope(user, q):
    if user.role != "foreman":
        return q
    return q.where(WorkerAbsence.worker_id.in_(select(Worker.id).where(Worker.tenant_id == user.tenant_id,
                                                                       Worker.work_center_id == _own_center(user))))


def _absence_guard(db, user, worker_id):
    if user.role == "foreman":
        w = db.get(Worker, worker_id)
        if w is None or w.tenant_id != user.tenant_id or w.work_center_id != _own_center(user):
            raise HTTPException(404, "Не найдено")


def _absence_check(user, a):
    if user.role == "foreman":
        _absence_guard(object_session(a), user, a.worker_id)


def _absence_create(db, user, data):
    _absence_guard(db, user, data["worker_id"])
    return data


# отсутствия: руководители — любые, бригадир — только работников своего участка
make_crud(router, "/absences", WorkerAbsence, AbsenceIn, AbsencePatch, "absence", fk={"worker_id": Worker},
          write_roles=STAFF, row_scope=_absence_scope, row_check=_absence_check, before_create=_absence_create)


class HolidayIn(BaseModel):
    holiday_date: date
    name: str = ""


class HolidayPatch(BaseModel):
    name: Optional[str] = None
    version: Optional[int] = None


make_crud(router, "/holidays", Holiday, HolidayIn, HolidayPatch, "holiday", order_by=Holiday.holiday_date)


# ------------------------------------------------------------------ изделия, маршруты, операции
class ProductIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    unit: str = Field("шт", max_length=24)


class ProductPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=160)
    unit: Optional[str] = Field(None, max_length=24)
    version: Optional[int] = None


def _after_product(db, user, obj):
    db.add(Routing(tenant_id=user.tenant_id, product_id=obj.id, version_no=1, is_current=True))   # маршрут v1


def _product_before_delete(db, user, obj):
    """Изделие удаляется вместе со своими версиями маршрута и операциями — если по нему нет живых заказов."""
    order_cleanup.purge_dead_for(db, user.tenant_id, OrderLine.product_id, obj.id, "изделие")
    rids = list(db.scalars(select(Routing.id).where(Routing.tenant_id == user.tenant_id, Routing.product_id == obj.id)))
    if rids:
        nodes_service.drop_for_routings(db, user.tenant_id, list(rids))
        db.execute(delete(Operation).where(Operation.tenant_id == user.tenant_id, Operation.routing_id.in_(rids)))
        db.execute(delete(Routing).where(Routing.tenant_id == user.tenant_id, Routing.id.in_(rids)))


make_crud(router, "/products", Product, ProductIn, ProductPatch, "product", after_create=_after_product, write_roles=CATALOG,
          before_delete=_product_before_delete)


def routing_out(r: Routing, used: bool) -> dict:
    return {"id": r.id, "product_id": r.product_id, "version_no": r.version_no, "name": r.name, "is_current": r.is_current,
            "used": used, "operations": [row(o) for o in r.operations]}


def _routing_used(db, user, routing_id: int) -> bool:
    return bool(db.scalar(select(func.count()).select_from(OrderLine).where(
        OrderLine.tenant_id == user.tenant_id, OrderLine.routing_id == routing_id, OrderLine.deleted_at.is_(None))))


@router.get("/products/{pid}/routings")
def product_routings(pid: int, user: User = Depends(require(*READERS)), db: Session = DB):
    get_or_404(db, Product, pid, user)
    rs = db.scalars(scoped(Routing, user).where(Routing.product_id == pid).order_by(Routing.version_no.desc()))
    return [routing_out(r, _routing_used(db, user, r.id)) for r in rs]


@router.get("/routings")
def all_routings(user: User = Depends(require(*READERS)), db: Session = DB):
    """Все версии маршрутов организации (кратко) — для выбора версии изделия в заказе."""
    rs = db.scalars(scoped(Routing, user).order_by(Routing.product_id, Routing.version_no.desc()))
    return {"items": [{"id": r.id, "product_id": r.product_id, "version_no": r.version_no, "name": r.name,
                       "is_current": r.is_current, "operations": len(r.operations)} for r in rs]}


class RoutingPatch(BaseModel):
    name: str = Field(max_length=120)


@router.patch("/routings/{rid}")
def rename_routing(rid: int, body: RoutingPatch, user: User = Depends(require(*CATALOG)), db: Session = DB):
    """Переименовать версию. Структуру версии это не меняет, поэтому можно и для используемой в заказах."""
    r = get_or_404(db, Routing, rid, user)
    name = body.name.strip()
    if r.name != name:
        audit.log(db, user, "routing", r.id, "update", {"name": [r.name, name]})
        r.name = name
    return routing_out(r, _routing_used(db, user, r.id))


@router.post("/products/{pid}/routings", status_code=201)
def new_routing_version(pid: int, copy: bool = True, name: str = "", user: User = Depends(require(*CATALOG)), db: Session = DB):
    """Новая версия маршрута; существующие позиции остаются на своей версии (BR-7)."""
    get_or_404(db, Product, pid, user)
    prev = db.scalar(scoped(Routing, user).where(Routing.product_id == pid, Routing.is_current.is_(True)))
    last = db.scalar(select(func.max(Routing.version_no)).where(Routing.tenant_id == user.tenant_id, Routing.product_id == pid)) or 0
    if prev:
        prev.is_current = False
    r = Routing(tenant_id=user.tenant_id, product_id=pid, version_no=last + 1, name=name.strip()[:120], is_current=True)
    db.add(r); db.flush()
    if prev and copy:
        for o in prev.operations:
            db.add(Operation(tenant_id=user.tenant_id, routing_id=r.id, name=o.name, norm_per_day=o.norm_per_day,
                             unit=o.unit, min_skill=o.min_skill, sequence=o.sequence, per_item=o.per_item,
                             hold_qty=o.hold_qty, hold_reason=o.hold_reason, hold_until=o.hold_until, start_after_pct=o.start_after_pct,
                             predecessors=list(o.predecessors) if o.predecessors is not None else None,
                             predecessor_pcts=dict(o.predecessor_pcts) if o.predecessor_pcts else None))
        db.flush()
        nodes_service.copy_nodes(db, user.tenant_id, prev.id, r.id)         # узлы переходят в новую версию вместе с операциями
        db.refresh(r)
    audit.log(db, user, "routing", r.id, "create", {"product_id": pid, "version_no": r.version_no, "name": r.name})
    return routing_out(r, False)


class OperationIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    norm_per_day: float = Pos
    unit: str = Field("шт", max_length=24)
    min_skill: float = Field(1, gt=0, le=10)
    sequence: float = Field(1, ge=0)
    per_item: float = Field(1, gt=0)
    hold_qty: float = Field(0, ge=0)
    hold_reason: str = ""
    hold_until: Optional[date] = None
    start_after_pct: Optional[float] = Field(None, ge=1, le=100)      # партия: старт после выполнения предыдущей операции на N %
    predecessors: Optional[list[str]] = Field(None, max_length=50)    # None — после всего предыдущего порядка; [] — без предшественников
    predecessor_pcts: Optional[dict[str, float]] = None                # партия по каждому предшественнику: {имя: %}; нет записи — start_after_pct


class OperationPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=160)
    norm_per_day: Optional[float] = Field(None, gt=0)
    unit: Optional[str] = None
    min_skill: Optional[float] = Field(None, gt=0, le=10)
    sequence: Optional[float] = Field(None, ge=0)
    per_item: Optional[float] = Field(None, gt=0)
    hold_qty: Optional[float] = Field(None, ge=0)
    hold_reason: Optional[str] = None
    hold_until: Optional[date] = None
    start_after_pct: Optional[float] = Field(None, ge=1, le=100)
    predecessors: Optional[list[str]] = Field(None, max_length=50)
    predecessor_pcts: Optional[dict[str, float]] = None
    version: Optional[int] = None


HOLD_FIELDS = {"hold_qty", "hold_reason", "hold_until"}
# то, что можно менять в маршруте, уже стоящем в заказах: название, порядок, связи, партия, блокировка, а также норма и количество операций
# на изделие (они пересчитывают объём и трудоёмкость во всех заказах на этой версии — после правки план помечается «устарел»)
SAFE_FIELDS = HOLD_FIELDS | {"name", "start_after_pct", "predecessors", "predecessor_pcts", "sequence", "norm_per_day", "per_item"}
RECALC_FIELDS = {"norm_per_day", "per_item"}


def levels_count(db, user) -> int:
    s = db.get(PlannerSettings, user.tenant_id)
    return len(s.qualifications or []) if s else MAX_QUAL_LEVELS


def check_level(db, user, value, what: str):
    n = levels_count(db, user)
    if value is not None and value > n:
        raise HTTPException(422, f"{what}: в организации {n} ур. квалификации. Число уровней настраивается в «Организация → Об организации»")
_IMMUTABLE = "Маршрут используется в позициях заказов: квалификацию и единицу измерения менять нельзя — создайте новую версию маршрута (название, порядок, предшественников, партию, блокировку, норму и количество на изделие менять можно, операции — добавлять и удалять)"


def _clean_predecessors(db, routing_id: int, name: str, sequence: float, preds, exclude_id: int | None = None):
    """Предшественники: операции этого маршрута с меньшим порядком, не сама операция. None — по порядку, как раньше."""
    if preds is None:
        return None
    names = list(dict.fromkeys(p.strip() for p in preds if p and p.strip()))
    others = {o.name: o for o in db.scalars(select(Operation).where(Operation.routing_id == routing_id, Operation.id != (exclude_id or 0)))}
    for n in names:
        if n == name:
            raise HTTPException(422, "Операция не может быть своим предшественником")
        if n not in others:
            raise HTTPException(422, f"Предшественник «{n}» не найден в маршруте")
        if others[n].sequence > sequence:
            raise HTTPException(422, f"Предшественник «{n}» должен идти раньше или в том же порядке: у него порядок {others[n].sequence:g}, у операции — {sequence:g}")
    seen: set = set()

    def depends_on_me(n: str) -> bool:                     # зависит ли n (прямо или через цепочку) от этой операции
        if n == name:
            return True
        if n in seen:
            return False
        seen.add(n)
        return any(depends_on_me(p) for p in (others[n].predecessors or []) if p in others or p == name)
    for n in names:
        if depends_on_me(n):
            raise HTTPException(422, f"«{n}» уже зависит от этой операции: так получится замкнутый круг")
    return names


def _clean_pcts(preds, pcts, strict: bool):
    """Партия по каждому предшественнику: только для выбранных предшественников, 1–100. strict — лишние имена это ошибка
    (при явной передаче); иначе молча отбрасываются (предшественника убрали из списка)."""
    if not pcts:
        return None
    if preds is None:
        if strict:
            raise HTTPException(422, "Партию по предшественникам можно задать, когда выбраны конкретные предшественники")
        return None
    out = {}
    for n, v in pcts.items():
        if n not in preds:
            if strict:
                raise HTTPException(422, f"«{n}» не входит в предшественники этой операции")
            continue
        if v is None or not (1 <= float(v) <= 100):
            raise HTTPException(422, f"Партия по предшественнику «{n}» — от 1 до 100 %")
        out[n] = float(v)
    return out or None


@router.post("/routings/{rid}/operations", status_code=201)
def add_operation(rid: int, body: OperationIn, user: User = Depends(require(*CATALOG)), db: Session = DB):
    r = get_or_404(db, Routing, rid, user)
    if db.scalar(select(Operation.id).where(Operation.routing_id == rid, Operation.name == body.name)):
        raise HTTPException(409, "Операция с таким названием уже есть в маршруте")
    check_level(db, user, body.min_skill, "Требуемая квалификация")
    data = body.model_dump()
    data["predecessors"] = _clean_predecessors(db, rid, body.name, body.sequence, body.predecessors)
    data["predecessor_pcts"] = _clean_pcts(data["predecessors"], body.predecessor_pcts, True)
    o = Operation(tenant_id=user.tenant_id, routing_id=rid, **data)
    db.add(o); db.flush()
    done = missing = 0
    if _routing_used(db, user, rid):                         # версия уже в заказах: новая операция попадает во все эти заказы
        done, missing = distribution.extend_to_orders(db, user, rid, o)
    audit.log(db, user, "operation", o.id, "create", {**body.model_dump(), "orders_distributed": done, "orders_undistributed": missing})
    return {**row(o), "orders_distributed": done, "orders_undistributed": missing}


@router.patch("/operations/{oid}")
def patch_operation(oid: int, body: OperationPatch, user: User = Depends(require(*CATALOG)), db: Session = DB):
    o = get_or_404(db, Operation, oid, user)
    data = body.model_dump(exclude_unset=True)
    ver = data.pop("version", None)
    if ver is not None and ver != o.version:
        raise HTTPException(409, "Запись изменена другим пользователем. Обновите страницу")
    if (set(data) - SAFE_FIELDS) and _routing_used(db, user, o.routing_id):
        raise HTTPException(409, _IMMUTABLE)
    if data.get("min_skill") is not None:
        check_level(db, user, data["min_skill"], "Требуемая квалификация")
    if "name" in data and db.scalar(select(Operation.id).where(
            Operation.routing_id == o.routing_id, Operation.name == data["name"], Operation.id != o.id)):
        raise HTTPException(409, "Операция с таким названием уже есть в маршруте")
    others = list(db.scalars(select(Operation).where(Operation.routing_id == o.routing_id, Operation.id != o.id)))
    new_name, new_seq = data.get("name", o.name), data.get("sequence", o.sequence)
    new_preds = _clean_predecessors(db, o.routing_id, new_name, new_seq, data["predecessors"] if "predecessors" in data else o.predecessors, o.id)
    if "predecessors" in data:
        data["predecessors"] = new_preds
    elif new_preds is not None and (new_seq != o.sequence or new_name != o.name):
        data["predecessors"] = new_preds
    if "predecessor_pcts" in data or "predecessors" in data:        # партия по предшественникам следует за списком предшественников
        explicit = "predecessor_pcts" in data
        data["predecessor_pcts"] = _clean_pcts(new_preds, data["predecessor_pcts"] if explicit else o.predecessor_pcts, explicit)
    if "sequence" in data:                       # порядок изменился: у тех, кто ссылается на эту операцию, он должен остаться больше
        for x in others:
            if x.predecessors and o.name in x.predecessors and x.sequence < new_seq:
                raise HTTPException(422, f"Операция «{x.name}» зависит от этой: её порядок не может быть меньше {new_seq:g}")
    changes = {k: [getattr(o, k), v] for k, v in data.items() if getattr(o, k) != v}
    old_name = o.name
    for k, (_, v) in changes.items():
        setattr(o, k, v)
    if "name" in changes:                        # переименование: ссылки у других операций обновляются
        for x in others:
            if x.predecessors and old_name in x.predecessors:
                x.predecessors = [new_name if n == old_name else n for n in x.predecessors]
                if x.predecessor_pcts and old_name in x.predecessor_pcts:
                    x.predecessor_pcts = {(new_name if n == old_name else n): v for n, v in x.predecessor_pcts.items()}
    affected = 0
    if changes:
        o.version += 1
        if RECALC_FIELDS & set(changes):          # норма или «на изделие» изменились: затронуты все живые заказы этой версии
            affected = db.scalar(select(func.count()).select_from(OrderLine).where(
                OrderLine.tenant_id == user.tenant_id, OrderLine.routing_id == o.routing_id, OrderLine.deleted_at.is_(None))) or 0
        audit.log(db, user, "operation", o.id, "update", {**changes, **({"orders_affected": affected} if affected else {})})
    return {**row(o), "orders_affected": affected}


def _op_facts(db, user, o: Operation) -> tuple:
    """(записей факта, сумма) по операции в живых заказах."""
    live = select(OrderLine.id).where(OrderLine.tenant_id == user.tenant_id, OrderLine.deleted_at.is_(None))
    n, q = db.execute(select(func.count(Fact.id), func.coalesce(func.sum(Fact.qty), 0.0)).where(
        Fact.tenant_id == user.tenant_id, Fact.operation_id == o.id, Fact.deleted_at.is_(None), Fact.order_line_id.in_(live))).one()
    return int(n), float(q)


@router.get("/operations/{oid}/delete-info")
def operation_delete_info(oid: int, user: User = Depends(require(*CATALOG)), db: Session = DB):
    """Что произойдёт при удалении операции: сколько факта по ней внесено и на какие операции его можно перенести."""
    o = get_or_404(db, Operation, oid, user)
    used = _routing_used(db, user, o.routing_id)
    others = list(db.scalars(select(Operation).where(Operation.routing_id == o.routing_id, Operation.id != o.id).order_by(Operation.sequence, Operation.id)))
    n, q = _op_facts(db, user, o)
    blocked = "Это единственная операция версии, которая используется в заказах: удалить её нельзя" if used and not others else None
    return {"id": o.id, "name": o.name, "used": used, "facts": n, "qty": q, "unit": o.unit, "blocked": blocked,
            "targets": [{"id": x.id, "name": x.name, "unit": x.unit, "sequence": x.sequence} for x in others]}


@router.delete("/operations/{oid}", status_code=204)
def delete_operation(oid: int, move_facts_to: Optional[int] = None, user: User = Depends(require(*CATALOG)), db: Session = DB):
    """Удалить операцию. Если по ней уже внесён факт — нужно указать операцию той же версии, на которую он переносится
    (move_facts_to): выполненная работа не теряется. Без факта удаляется как раньше."""
    o = get_or_404(db, Operation, oid, user)
    moved = None
    if _routing_used(db, user, o.routing_id):
        if db.scalar(select(func.count()).select_from(Operation).where(Operation.routing_id == o.routing_id)) <= 1:
            raise HTTPException(409, "Это единственная операция версии, которая используется в заказах: удалить её нельзя")
        n, _ = _op_facts(db, user, o)
        if n:
            if move_facts_to is None:
                raise HTTPException(409, f"По операции внесён факт ({n}). Укажите операцию, на которую его перенести")
            target = get_or_404(db, Operation, move_facts_to, user)
            if target.id == o.id or target.routing_id != o.routing_id:
                raise HTTPException(422, "Факт можно перенести только на другую операцию этой же версии маршрута")
            moved = {"to": target.id, "to_name": target.name, **order_cleanup.transfer_facts(db, user.tenant_id, o, target)}
    order_cleanup.drop_operations(db, user.tenant_id, [o.id])
    for x in db.scalars(select(Operation).where(Operation.routing_id == o.routing_id, Operation.id != o.id)):
        if x.predecessors and o.name in x.predecessors:      # удалённый предшественник убирается из списка; если список опустел — снова «по порядку»
            left = [n for n in x.predecessors if n != o.name]
            x.predecessors = left or None
            if x.predecessor_pcts:
                x.predecessor_pcts = {n: v for n, v in x.predecessor_pcts.items() if n != o.name} or None
    db.delete(o)
    audit.log(db, user, "operation", oid, "delete", {"name": o.name, "facts_moved": moved} if moved else None)


class MoveIn(BaseModel):
    direction: str = Field(pattern="^(up|down)$")


@router.post("/operations/{oid}/move")
def move_operation(oid: int, body: MoveIn, user: User = Depends(require(*CATALOG)), db: Session = DB):
    """Сдвинуть операцию на порядок выше или ниже. Операция из группы параллельных выделяется в отдельный порядок рядом с группой,
    одиночная меняется местами с соседним порядком. Номера порядка затем пересчитываются в 1, 2, 3…; предшественники сохраняются
    (если сдвиг их нарушает — отказ с пояснением). Работает и для версии, уже стоящей в заказах."""
    o = get_or_404(db, Operation, oid, user)
    ops = list(db.scalars(select(Operation).where(Operation.routing_id == o.routing_id)))
    seqs = sorted({x.sequence for x in ops})
    i = seqs.index(o.sequence)
    alone = sum(1 for x in ops if x.sequence == o.sequence) == 1
    if body.direction == "up":
        if alone and i == 0:
            return routing_out(db.get(Routing, o.routing_id), _routing_used(db, user, o.routing_id))
        new = (seqs[i - 1] if alone else o.sequence) - 0.5
    else:
        if alone and i == len(seqs) - 1:
            return routing_out(db.get(Routing, o.routing_id), _routing_used(db, user, o.routing_id))
        new = (seqs[i + 1] if alone else o.sequence) + 0.5
    trial = {x.id: (new if x.id == o.id else x.sequence) for x in ops}
    rank = {v: k + 1 for k, v in enumerate(sorted(set(trial.values())))}
    by_name = {x.name: x for x in ops}
    for x in ops:                                         # предшественники не должны оказаться позже зависимой операции
        for p in (x.predecessors or []):
            if p in by_name and rank[trial[by_name[p].id]] > rank[trial[x.id]]:
                raise HTTPException(422, f"Так «{x.name}» окажется раньше своего предшественника «{p}». Сначала измените предшественников")
    changes = {}
    for x in ops:
        v = float(rank[trial[x.id]])
        if x.sequence != v:
            changes[x.id] = [x.sequence, v]
            x.sequence = v
            x.version += 1
    audit.log(db, user, "operation", o.id, "move", {"direction": body.direction, "sequence": changes})
    db.flush()
    r = db.get(Routing, o.routing_id)
    db.refresh(r)
    return routing_out(r, _routing_used(db, user, o.routing_id))


@router.delete("/routings/{rid}", status_code=204)
def delete_routing(rid: int, user: User = Depends(require(*CATALOG)), db: Session = DB):
    """Удалить версию маршрута. Нельзя, если она в живых заказах или если это единственная версия изделия.
    Удалённые заказы на неё стираются окончательно; если удалена текущая версия, текущей становится самая новая из оставшихся."""
    r = get_or_404(db, Routing, rid, user)
    if _routing_used(db, user, rid):
        n = db.scalar(select(func.count()).select_from(OrderLine).where(OrderLine.tenant_id == user.tenant_id, OrderLine.routing_id == rid,
                                                                        OrderLine.deleted_at.is_(None)))
        raise HTTPException(409, f"Версия используется в заказах ({n}). Удалите эти заказы или переведите их на другую версию")
    left = list(db.scalars(select(Routing).where(Routing.tenant_id == user.tenant_id, Routing.product_id == r.product_id, Routing.id != rid)
                           .order_by(Routing.version_no.desc())))
    if not left:
        raise HTTPException(409, "Это единственная версия изделия: удалить её нельзя")
    order_cleanup.purge_dead_for(db, user.tenant_id, OrderLine.routing_id, rid, "версию")
    order_cleanup.drop_operations(db, user.tenant_id, [o.id for o in r.operations])
    nodes_service.drop_for_routings(db, user.tenant_id, [rid])
    db.execute(delete(Operation).where(Operation.tenant_id == user.tenant_id, Operation.routing_id == rid))
    was_current = r.is_current
    audit.log(db, user, "routing", rid, "delete", {"product_id": r.product_id, "version_no": r.version_no, "name": r.name})
    db.expire(r)
    db.execute(delete(Routing).where(Routing.tenant_id == user.tenant_id, Routing.id == rid))
    if was_current:
        left[0].is_current = True


# ------------------------------------------------------------------ загрузка каталога из файла
CATALOG_IMPORT_LIMIT = 2000


class CatalogRow(BaseModel):
    product: str = ""
    unit: str = ""
    version_name: str = ""
    operation: str = ""
    sequence: str = ""
    norm_per_day: str = ""
    min_skill: str = ""               # число или название уровня квалификации организации
    per_item: str = ""


class CatalogImportIn(BaseModel):
    rows: list[CatalogRow] = Field(max_length=CATALOG_IMPORT_LIMIT)
    on_existing: str = Field("skip", pattern="^(skip|version)$")     # изделие уже есть: пропустить или добавить новую версию
    dry_run: bool = False


def _num(text: str) -> Optional[float]:
    t = (text or "").strip().replace(" ", "").replace("\u00a0", "").replace(",", ".")
    if not t:
        return None
    try:
        return float(t)
    except ValueError:
        raise ValueError(text)


@router.post("/products/import")
def import_catalog(body: CatalogImportIn, user: User = Depends(require(*CATALOG)), db: Session = DB):
    """Загрузка изделий и операций из файла (по строке на операцию; строки уже разобраны клиентом). Всё или ничего.
    Новое изделие создаётся с версией v1; если изделие есть — по выбору пропускается или получает новую версию."""
    if not body.rows:
        raise HTTPException(422, "В файле нет строк с изделиями")
    st = db.get(PlannerSettings, user.tenant_id)
    quals = [q.strip().lower() for q in ((st.qualifications if st else None) or [])]
    levels = len(quals) or MAX_QUAL_LEVELS
    errors, groups = [], {}
    for i, r in enumerate(body.rows, start=1):
        pname = r.product.strip()
        if not pname:
            errors.append({"row": i, "message": "Не указано изделие"})
            continue
        if len(pname) > 160:
            errors.append({"row": i, "message": "Название изделия длиннее 160 символов"})
            continue
        oname = r.operation.strip()
        try:
            norm, seq, per = _num(r.norm_per_day), _num(r.sequence), _num(r.per_item)
            skill_txt = r.min_skill.strip()
            if not skill_txt:
                skill = 1.0
            elif skill_txt.lower() in quals:
                skill = float(quals.index(skill_txt.lower()) + 1)
            else:
                skill = _num(skill_txt)
        except ValueError as e:
            errors.append({"row": i, "message": f"Не удалось прочитать число «{e.args[0]}»"})
            continue
        if not oname:
            errors.append({"row": i, "message": f"У изделия «{pname}» не указана операция"})
            continue
        if norm is None or norm <= 0:
            errors.append({"row": i, "message": f"Операция «{oname}»: норма за день должна быть больше нуля"})
            continue
        if per is not None and per <= 0:
            errors.append({"row": i, "message": f"Операция «{oname}»: «На изделие» должно быть больше нуля"})
            continue
        if skill is None or not (0 < skill <= levels):
            errors.append({"row": i, "message": f"Операция «{oname}»: квалификация должна быть уровнем от 1 до {levels}"})
            continue
        g = groups.setdefault(pname.lower(), {"name": pname, "unit": r.unit.strip()[:24] or "шт", "version": r.version_name.strip()[:120], "ops": []})
        if any(o["name"].lower() == oname.lower() for o in g["ops"]):
            errors.append({"row": i, "message": f"Операция «{oname}» повторяется у изделия «{pname}»"})
            continue
        g["ops"].append({"name": oname[:160], "norm_per_day": norm, "min_skill": skill, "per_item": per if per is not None else 1.0,
                         "sequence": seq if seq is not None else float(len(g["ops"]) + 1)})
    if errors:
        return {"created": 0, "versions": 0, "skipped": [], "errors": errors, "dry_run": body.dry_run}
    existing = {p.name.lower(): p for p in db.scalars(scoped(Product, user))}
    created = versions = 0
    skipped = []
    for key, g in groups.items():
        prod = existing.get(key)
        if prod is not None and body.on_existing == "skip":
            skipped.append(prod.name)
            continue
        if body.dry_run:
            versions, created = (versions + 1, created) if prod else (versions, created + 1)
            continue
        if prod is None:
            prod = Product(tenant_id=user.tenant_id, name=g["name"], unit=g["unit"])
            db.add(prod)
            db.flush()
            audit.log(db, user, "product", prod.id, "create", {"name": prod.name, "import": True})
            version_no = 1
            created += 1
        else:
            prev = db.scalar(scoped(Routing, user).where(Routing.product_id == prod.id, Routing.is_current.is_(True)))
            if prev:
                prev.is_current = False
            version_no = (db.scalar(select(func.max(Routing.version_no)).where(
                Routing.tenant_id == user.tenant_id, Routing.product_id == prod.id)) or 0) + 1
            versions += 1
        r = Routing(tenant_id=user.tenant_id, product_id=prod.id, version_no=version_no, name=g["version"], is_current=True)
        db.add(r)
        db.flush()
        for o in g["ops"]:
            db.add(Operation(tenant_id=user.tenant_id, routing_id=r.id, unit=prod.unit, **o))
        audit.log(db, user, "routing", r.id, "create", {"product_id": prod.id, "version_no": version_no, "operations": len(g["ops"]), "import": True})
    return {"created": created, "versions": versions, "skipped": skipped, "errors": [], "dry_run": body.dry_run}


# ------------------------------------------------------------------ позиции заказов
ORDER_STATUSES = "^(draft|planned|done|cancelled)$"


class OrderLineIn(BaseModel):
    project_id: int
    product_id: int
    routing_id: Optional[int] = None
    ext_id: Optional[str] = Field(None, max_length=64)
    customer: str = Field("", max_length=160)
    qty: float = Field(gt=0, le=10_000_000)
    due_date: Optional[date] = None
    priority: int = Field(1, ge=1, le=99)
    status: str = Field("planned", pattern=ORDER_STATUSES)


class OrderLinePatch(BaseModel):
    project_id: Optional[int] = None
    routing_id: Optional[int] = None
    ext_id: Optional[str] = Field(None, max_length=64)
    customer: Optional[str] = Field(None, max_length=160)
    qty: Optional[float] = Field(None, gt=0, le=10_000_000)
    due_date: Optional[date] = None
    priority: Optional[int] = Field(None, ge=1, le=99)
    status: Optional[str] = Field(None, pattern=ORDER_STATUSES)
    version: Optional[int] = None


def _ext_free(db, user, ext_id, exclude_id=None):
    if not ext_id:
        return
    q = scoped(OrderLine, user).where(OrderLine.ext_id == ext_id)
    if exclude_id:
        q = q.where(OrderLine.id != exclude_id)
    if db.scalar(q.limit(1)):
        raise HTTPException(409, f"Позиция с номером «{ext_id}» уже есть")


def _ol_before_create(db, user, data):
    data["ext_id"] = (data.get("ext_id") or "").strip() or None
    _ext_free(db, user, data["ext_id"])
    if data.get("routing_id") is None:
        cur = db.scalar(scoped(Routing, user).where(Routing.product_id == data["product_id"], Routing.is_current.is_(True)))
        if not cur:
            raise HTTPException(422, "У изделия нет маршрута")
        data["routing_id"] = cur.id
    else:
        r = get_or_404(db, Routing, data["routing_id"], user)
        if r.product_id != data["product_id"]:
            raise HTTPException(422, "Маршрут относится к другому изделию")
    if not db.scalar(select(func.count()).select_from(Operation).where(Operation.routing_id == data["routing_id"])):
        raise HTTPException(422, "В маршруте изделия нет ни одной операции — добавьте операции")
    return data


def _ol_before_update(db, user, obj, data):
    for k in ("routing_id", "customer"):          # пустое значение не стирает обязательное поле
        if k in data and data[k] is None:
            data.pop(k)
    if "ext_id" in data:
        data["ext_id"] = (data["ext_id"] or "").strip() or None
        _ext_free(db, user, data["ext_id"], obj.id)
    if data.get("routing_id") is not None:
        r = get_or_404(db, Routing, data["routing_id"], user)
        if r.product_id != obj.product_id:
            raise HTTPException(422, "Маршрут относится к другому изделию")
        if r.id != obj.routing_id:           # другая версия — другие операции: распределение начинается заново
            distribution.clear(db, user, obj.id)
            distribution.auto_assign(db, user, obj.id, r.id)
    return data


def _ol_after_create(db, user, obj):
    distribution.auto_assign(db, user, obj.id, obj.routing_id)


def _ol_before_delete(db, user, obj):
    order_cleanup.detach_plan(db, user.tenant_id, obj.id)         # из истории и недовыполнения заказ исчезает
    distribution.clear(db, user, obj.id)
    db.execute(delete(WorkerOrderLine).where(WorkerOrderLine.order_line_id == obj.id,
                                             WorkerOrderLine.tenant_id == user.tenant_id))


class DistributionItem(BaseModel):
    operation_id: int
    work_center_ids: list[int] = Field(max_length=200)


class DistributionIn(BaseModel):
    assignments: list[DistributionItem] = Field(max_length=500)


@router.get("/order-lines/{oid}/operations")
def order_line_operations(oid: int, user: User = Depends(require(*READERS)), db: Session = DB):
    """Операции позиции заказа и их участки. Бригадир видит только операции своего участка."""
    return distribution.view(db, user, get_or_404(db, OrderLine, oid, user))


@router.put("/order-lines/{oid}/operations")
def distribute_order_line(oid: int, body: DistributionIn, user: User = Depends(require(*MANAGERS)), db: Session = DB):
    """Задать участки операций позиции. Перечисленные операции получают ровно указанный набор участков
    (пустой список — операция снова не распределена); не перечисленные не меняются."""
    ol = get_or_404(db, OrderLine, oid, user)
    ops = {o.id: o for o in db.scalars(select(Operation).where(Operation.routing_id == ol.routing_id))}
    centers = {c.id: c for c in distribution.centers_of(db, user)}
    changes = {}
    for it in body.assignments:
        if it.operation_id not in ops:
            raise HTTPException(422, "Операция не относится к маршруту позиции")
        want = set(it.work_center_ids)
        if want - set(centers):
            raise HTTPException(422, "Участок не найден")
        have = set(db.scalars(select(OrderLineOperation.work_center_id).where(
            OrderLineOperation.order_line_id == ol.id, OrderLineOperation.operation_id == it.operation_id)))
        if have == want:
            continue
        db.execute(delete(OrderLineOperation).where(OrderLineOperation.order_line_id == ol.id,
                                                    OrderLineOperation.operation_id == it.operation_id))
        for cid in sorted(want):
            db.add(OrderLineOperation(tenant_id=user.tenant_id, order_line_id=ol.id, operation_id=it.operation_id, work_center_id=cid))
        changes[ops[it.operation_id].name] = [sorted(centers[c].name for c in have if c in centers), sorted(centers[c].name for c in want)]
    if changes:
        db.flush()
        audit.log(db, user, "order_line", ol.id, "distribute", changes)
    return distribution.view(db, user, ol)


@router.get("/order-distribution")
def order_distribution(user: User = Depends(require(*MANAGERS)), db: Session = DB):
    """Сколько операций каждой позиции распределено по участкам."""
    return {"items": distribution.summary(db, user)}


make_crud(router, "/order-lines", OrderLine, OrderLineIn, OrderLinePatch, "order_line",
          fk={"project_id": Project, "product_id": Product}, before_create=_ol_before_create,
          before_update=_ol_before_update, before_delete=_ol_before_delete, after_create=_ol_after_create)


# ------------------------------------------------------------------ допуски исполнителей к позициям (BR-9)
class AccessIn(BaseModel):
    order_line_ids: list[int]


def _access_worker(db, user, wid: int) -> Worker:
    w = get_or_404(db, Worker, wid, user)
    _worker_check(user, w)                                   # бригадиру чужой работник «не существует»
    return w


def _selectable_orders(db, user) -> Optional[set]:
    """Позиции, к которым можно допускать: руководителю — любые, бригадиру — те, где есть операции его участка."""
    return distribution.order_ids_of_center(db, user, user.work_center_id) if user.role == "foreman" else None


@router.get("/workers/{wid}/access")
def get_access(wid: int, user: User = Depends(require(*READERS)), db: Session = DB):
    _access_worker(db, user, wid)
    ids = db.scalars(select(WorkerOrderLine.order_line_id).where(
        WorkerOrderLine.tenant_id == user.tenant_id, WorkerOrderLine.worker_id == wid))
    sel = _selectable_orders(db, user)
    return {"order_line_ids": sorted(ids), "note": "Пусто — допущен ко всем позициям",
            "selectable_ids": None if sel is None else sorted(sel)}               # None — можно выбирать любые


@router.put("/workers/{wid}/access")
def put_access(wid: int, body: AccessIn, user: User = Depends(require(*STAFF)), db: Session = DB):
    """Допуски работника к позициям (пусто — ко всем). Бригадир задаёт допуски своих работников только по позициям своего участка;
    допуски к другим позициям (их ставит руководитель) он не видит и не меняет."""
    _access_worker(db, user, wid)
    ids = set(body.order_line_ids)
    for i in ids:
        get_or_404(db, OrderLine, i, user)
    sel = _selectable_orders(db, user)
    existing = set(db.scalars(select(WorkerOrderLine.order_line_id).where(WorkerOrderLine.tenant_id == user.tenant_id,
                                                                          WorkerOrderLine.worker_id == wid)))
    if sel is not None:
        if ids - sel:
            raise HTTPException(403, "Бригадир допускает работников только к позициям своего участка")
        ids |= existing - sel                                # чужие допуски сохраняются как есть
    ids = sorted(ids)
    db.execute(delete(WorkerOrderLine).where(WorkerOrderLine.tenant_id == user.tenant_id, WorkerOrderLine.worker_id == wid))
    for i in ids:
        db.add(WorkerOrderLine(tenant_id=user.tenant_id, worker_id=wid, order_line_id=i))
    audit.log(db, user, "worker_access", wid, "update", {"order_line_ids": ids})
    return {"order_line_ids": ids}


# ------------------------------------------------------------------ настройки планировщика
class SettingsPatch(BaseModel):
    max_workers_per_op: Optional[int] = Field(None, ge=1, le=50)
    freeze_days: Optional[int] = Field(None, ge=0, le=5)
    today_load_threshold: Optional[float] = Field(None, ge=0, le=1)
    min_start_share: Optional[float] = Field(None, ge=0.1, le=1)
    priority_strictness: Optional[float] = Field(None, ge=0, le=100)
    efficiency: Optional[float] = Field(None, gt=0, le=1.5)
    work_weekdays: Optional[str] = Field(None, pattern=r"^[0-6](,[0-6])*$")
    shift_hours: Optional[float] = Field(None, gt=0, le=24)
    fix_group_start: Optional[bool] = None
    fact_confirmation: Optional[bool] = None
    realistic_mode: Optional[bool] = None
    min_chunk_share: Optional[float] = Field(None, ge=0.1, le=1)
    max_tasks_per_day: Optional[int] = Field(None, ge=1, le=10)
    qualifications: Optional[list[str]] = Field(None, min_length=1, max_length=MAX_QUAL_LEVELS)


def settings_out(s: PlannerSettings) -> dict:
    return {c.name: getattr(s, c.name) for c in s.__table__.columns if c.name not in ("tenant_id", "updated_by", "snapshot_on")}


@router.get("/settings")
def get_settings(user: User = Depends(require(*READERS)), db: Session = DB):
    return settings_out(db.get(PlannerSettings, user.tenant_id))


@router.patch("/settings")
def patch_settings(body: SettingsPatch, user: User = Depends(require(*MANAGERS)), db: Session = DB):
    s = db.get(PlannerSettings, user.tenant_id)
    data = body.model_dump(exclude_unset=True)
    if data.get("qualifications") is not None:
        names = [str(x).strip() for x in data["qualifications"]]
        if any(not x or len(x) > 40 for x in names) or len({x.lower() for x in names}) != len(names):
            raise HTTPException(422, "Названия уровней: непустые (до 40 знаков) и без повторов")
        data["qualifications"] = names
        top_w = db.scalar(select(func.max(Worker.skill)).where(Worker.tenant_id == user.tenant_id)) or 0
        top_o = db.scalar(select(func.max(Operation.min_skill)).where(Operation.tenant_id == user.tenant_id)) or 0
        if max(top_w, top_o) > len(names):
            raise HTTPException(409, f"Уровней не может быть меньше {int(-(-max(top_w, top_o) // 1))}: этот уровень указан у работников или операций. Сначала измените их")
    changes = {}
    for k, v in data.items():
        if v is not None and getattr(s, k) != v:
            changes[k] = [getattr(s, k), v]
            setattr(s, k, v)
    if changes:
        s.updated_by = user.id
        audit.log(db, user, "settings", user.tenant_id, "update", changes)
    return settings_out(s)


# ------------------------------------------------------------------ журнал изменений
@router.get("/audit")
def audit_list(limit: int = 100, before: int = 0, entity: Optional[str] = None,
               user: User = Depends(require(*MANAGERS)), db: Session = DB):
    q = select(AuditLog, User.name).outerjoin(User, User.id == AuditLog.user_id).where(AuditLog.tenant_id == user.tenant_id)
    if before:
        q = q.where(AuditLog.id < before)
    if entity:
        q = q.where(AuditLog.entity == entity)
    lim = min(max(limit, 1), 500)
    rows = db.execute(q.order_by(AuditLog.id.desc()).limit(lim + 1)).all()
    more = len(rows) > lim
    rows = rows[:lim]
    return {"items": [{"id": a.id, "at": a.created_at.isoformat(), "user": n, "entity": a.entity, "entity_id": a.entity_id,
                       "action": a.action, "changes": a.changes} for a, n in rows],
            "next_before": rows[-1][0].id if more else None}
