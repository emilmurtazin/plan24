"""Этап 20: имя и фамилия работника, массовое изменение настроек, станки, загрузка «на лету», выполненное в сетке назначений."""
from datetime import timedelta

from conftest import TODAY


def workers(o, role="owner"):
    return o.get("/workers", role).json()["items"]


# ------------------------------------------------------------------ имя и фамилия
def test_worker_first_and_last_name(full_org):
    o = full_org
    r = o.post("/workers", json={"first_name": "Пётр", "last_name": "Сидоров", "perf": 1, "skill": 1})
    assert r.status_code == 201, r.text
    w = r.json()
    assert (w["first_name"], w["last_name"], w["name"]) == ("Пётр", "Сидоров", "Пётр Сидоров")
    assert o.post("/workers", json={"first_name": "Пётр", "last_name": "Сидоров"}).status_code == 409           # полное имя уникально
    assert o.post("/workers", json={"first_name": "Анна", "last_name": ""}).status_code == 422                 # в новых полях фамилия обязательна
    assert o.post("/workers", json={"first_name": "", "last_name": "Иванова"}).status_code == 422
    # старый клиент: одно поле name
    legacy = o.post("/workers", json={"name": "Олег Громов"}).json()
    assert (legacy["first_name"], legacy["last_name"]) == ("Олег", "Громов")
    # правка по частям; полное имя пересобирается
    r = o.patch(f"/workers/{w['id']}", json={"last_name": "Сидоренко", "version": w["version"]})
    assert r.status_code == 200 and r.json()["name"] == "Пётр Сидоренко" and r.json()["first_name"] == "Пётр"
    assert o.patch(f"/workers/{w['id']}", json={"first_name": "  "}).status_code == 422
    r = o.patch(f"/workers/{w['id']}", json={"name": "Иван Крылов"})
    assert r.json()["first_name"] == "Иван" and r.json()["last_name"] == "Крылов"
    # у записи из одного слова фамилии нет — её можно не заполнять
    one = o.post("/workers", json={"name": "Сборщик9"}).json()
    assert one["last_name"] == "" and o.patch(f"/workers/{one['id']}", json={"first_name": "Сборщик10"}).status_code == 200


# ------------------------------------------------------------------ массовое изменение
def test_workers_bulk_update(full_org):
    o = full_org
    ws = workers(o)
    ids = [w["id"] for w in ws[:3]]
    r = o.post("/workers/bulk", json={"ids": ids, "changes": {"auto_plan": False}})
    assert r.status_code == 200, r.text
    assert r.json() == {"selected": 3, "updated": 3, "unchanged": 0, "replan_needed": True}
    assert all(w["auto_plan"] is False for w in workers(o) if w["id"] in ids) and all(w["auto_plan"] for w in workers(o) if w["id"] not in ids)
    again = o.post("/workers/bulk", json={"ids": ids, "changes": {"auto_plan": False}}).json()
    assert again["updated"] == 0 and again["unchanged"] == 3 and again["replan_needed"] is False
    r = o.post("/workers/bulk", json={"ids": ids[:2], "changes": {"status": "unavailable", "perf": 1.5}}).json()
    assert r["updated"] == 2
    ch = {w["id"]: w for w in workers(o)}
    assert ch[ids[0]]["status"] == "unavailable" and ch[ids[0]]["perf"] == 1.5 and ch[ids[2]]["status"] == "available"
    assert ch[ids[0]]["version"] > 1
    assert o.post("/workers/bulk", json={"ids": ids, "changes": {}}).status_code == 422
    assert o.post("/workers/bulk", json={"ids": [], "changes": {"auto_plan": True}}).status_code == 422
    assert o.post("/workers/bulk", json={"ids": ids + [999999], "changes": {"auto_plan": True}}).status_code == 404
    assert ch[ids[0]]["auto_plan"] is False                                                                  # при ошибке ничего не менялось
    assert o.post("/workers/bulk", json={"ids": ids, "changes": {"status": "bogus"}}).status_code == 422
    assert o.post("/workers/bulk", json={"ids": ids, "changes": {"auto_plan": None}}).status_code == 422
    # участок: перевод разрешён руководителю, снятие с участка — null
    wc = o.wcs[1]["id"]
    assert o.post("/workers/bulk", json={"ids": ids, "changes": {"work_center_id": wc}}).json()["updated"] >= 1
    assert all(w["work_center_id"] == wc for w in workers(o) if w["id"] in ids)
    assert o.post("/workers/bulk", json={"ids": ids, "changes": {"work_center_id": None}}).status_code == 200
    assert all(w["work_center_id"] is None for w in workers(o) if w["id"] in ids)
    assert o.post("/workers/bulk", "viewer", json={"ids": ids, "changes": {"auto_plan": True}}).status_code == 403


def test_workers_bulk_foreman_scope(full_org):
    o = full_org
    own, other = o.wcs[0]["id"], o.wcs[1]["id"]
    mine = [w["id"] for w in workers(o) if w["work_center_id"] == own]
    foreign = [w["id"] for w in workers(o) if w["work_center_id"] == other]
    assert mine and foreign
    assert o.post("/workers/bulk", "foreman", json={"ids": mine, "changes": {"auto_plan": False}}).status_code == 200
    assert o.post("/workers/bulk", "foreman", json={"ids": mine + foreign[:1], "changes": {"auto_plan": True}}).status_code == 404
    assert o.post("/workers/bulk", "foreman", json={"ids": mine, "changes": {"work_center_id": other}}).status_code == 403
    assert all(w["auto_plan"] is False for w in workers(o) if w["id"] in mine)                               # чужой id остановил всю операцию


# ------------------------------------------------------------------ станки
def test_machines_and_access(full_org):
    o = full_org
    own, other = o.wcs[0]["id"], o.wcs[1]["id"]
    m = o.post("/machines", json={"name": "Форматно-раскроечный", "work_center_id": other, "note": "Altendorf"})
    assert m.status_code == 201, m.text
    m = m.json()
    assert m["status"] == "available" and m["work_center_id"] == other
    assert o.post("/machines", json={"name": "Форматно-раскроечный"}).status_code == 409
    assert o.patch(f"/machines/{m['id']}", json={"status": "unavailable", "version": m["version"]}).json()["status"] == "unavailable"
    assert o.post("/machines", json={"name": "Х", "status": "broken"}).status_code == 422
    ids = [w["id"] for w in workers(o)][:2]
    assert o.put(f"/machines/{m['id']}/workers", json={"worker_ids": ids}).json()["worker_ids"] == sorted(ids)
    assert o.get("/machines-access").json()["access"][str(m["id"])] == sorted(ids)
    assert o.put(f"/machines/{m['id']}/workers", json={"worker_ids": [999999]}).status_code == 404
    # бригадир: свои станки, чужих не видит
    assert o.post("/machines", "foreman", json={"name": "Чужой", "work_center_id": other}).status_code == 403      # только на свой участок
    mine = o.post("/machines", "foreman", json={"name": "Кромочный"})
    assert mine.status_code == 201 and mine.json()["work_center_id"] == own                                   # станок встаёт на участок бригадира
    names = [x["name"] for x in o.get("/machines", "foreman").json()["items"]]
    assert names == ["Кромочный"]
    assert o.get(f"/machines/{m['id']}", "foreman").status_code == 404
    assert o.patch(f"/machines/{mine.json()['id']}", "foreman", json={"work_center_id": other}).status_code == 403
    assert o.put(f"/machines/{m['id']}/workers", "foreman", json={"worker_ids": []}).status_code == 404
    assert o.post("/machines", "viewer", json={"name": "Y"}).status_code == 403
    # удаление станка и работника очищает допуски
    assert o.delete(f"/machines/{m['id']}").status_code == 204
    assert str(m["id"]) not in o.get("/machines-access").json()["access"]
    mid = mine.json()["id"]
    w = o.post("/workers", json={"first_name": "Кирилл", "last_name": "Токарев", "work_center_id": own}).json()
    o.put(f"/machines/{mid}/workers", json={"worker_ids": [w["id"]]})
    assert o.delete(f"/workers/{w['id']}").status_code == 204
    assert o.get("/machines-access").json()["access"][str(mid)] == []


# ------------------------------------------------------------------ загрузка «на лету»
def _grid_target(o):
    o.patch("/settings", json={"freeze_days": 0})
    o.replan_all()
    oid = o.get("/plan-grid/orders").json()["items"][0]["order_line_id"]
    g = o.get("/plan-grid", params={"order_line_id": oid, "start": (TODAY + timedelta(days=7)).isoformat()}).json()
    days = [d["date"] for d in g["days"] if d["workday"] and not d["past"]]
    for day in days:
        for op in g["operations"]:
            for wid in op["eligible"]:
                w = next(x for x in g["workers"] if x["id"] == wid)
                if day not in w["absent"] and w["load"][day] < 0.9 and not any(it["worker_id"] == wid for it in op["cells"][day]):
                    return oid, op, w, day
    raise AssertionError("нет свободного работника")


def test_load_updates_without_replan(full_org):
    o = full_org
    oid, op, w, day = _grid_target(o)
    before = o.get("/reports/load").json()
    assert before["live"] is True
    base = before["plan"].get(w["name"], {}).get(day, 0)
    r = o.post("/plan-grid/assign", json={"order_line_id": oid, "operation_id": op["operation_id"], "plan_date": day, "worker_id": w["id"]})
    assert r.status_code in (200, 201), r.text
    after = o.get("/reports/load").json()                                     # перепланирования не было — загрузка уже видна
    assert after["plan"][w["name"]][day] > base
    # убрали назначение — загрузка вернулась
    assert o.delete(f"/plan-grid/assign/{r.json()['item']['id']}").status_code in (200, 204)
    assert o.get("/reports/load").json()["plan"].get(w["name"], {}).get(day, 0) == base
    # факт виден сразу
    pre = o.get("/reports/load").json()["fact"].get(o.w1["name"], {}).get(TODAY.isoformat(), 0)
    t = o.get("/reports/day").json()["workers"]
    row = next(x for x in t if x["worker_id"] == o.w1["id"])["tasks"][0]
    assert o.post("/facts", json={"fact_date": TODAY.isoformat(), "order_line_id": row["order_line_id"], "operation_id": row["operation_id"],
                                  "worker_id": o.w1["id"], "qty": 2, "note": "тест"}).status_code == 200
    post = o.get("/reports/load").json()["fact"][o.w1["name"]][TODAY.isoformat()]
    assert post > pre
    # работника выключили из автопланирования — в загрузке остаётся только с данными; недоступный без данных не мешает
    assert o.get("/reports/load", "foreman").json()["workers"]


# ------------------------------------------------------------------ назначения: выполненное за прошедшие дни
def test_grid_shows_done_per_past_day(full_org):
    o = full_org
    o.patch("/settings", json={"freeze_days": 0})
    o.replan_all()
    oid = o.get("/plan-grid/orders").json()["items"][0]["order_line_id"]
    y = TODAY - timedelta(days=2)
    g = o.get("/plan-grid", params={"order_line_id": oid, "start": y.isoformat()}).json()
    op = g["operations"][0]
    for q, wk in ((2, o.w1), (3, None)):
        body = {"fact_date": y.isoformat(), "order_line_id": oid, "operation_id": op["operation_id"], "qty": q, "note": "тест"}
        if wk:
            r = o.post("/facts", json={**body, "worker_id": wk["id"]})
        else:
            r = o.post("/facts/order", json={**body, "work_center_id": op["section_ids"][0] if op["section_ids"] else None})
        assert r.status_code == 200, r.text
    g = o.get("/plan-grid", params={"order_line_id": oid, "start": y.isoformat()}).json()
    cell = next(x for x in g["operations"] if x["operation_id"] == op["operation_id"])["done_cells"][y.isoformat()]
    assert cell["qty"] == 5 and {(b["worker"], b["qty"]) for b in cell["by"]} == {(o.w1["name"], 2), (None, 3)}
    assert TODAY.isoformat() not in next(x for x in g["operations"] if x["operation_id"] == op["operation_id"])["done_cells"]
