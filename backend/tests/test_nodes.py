"""Узлы маршрута: состав, загрузка файлом, факт по узлу (отметка операций «на нужное количество», не трогая больше выполненное)."""
import math
from datetime import timedelta

from conftest import TODAY


def setup(o):
    o.patch("/settings", json={"freeze_days": 0})
    o.replan_all()
    line = o.get("/flow-map/targets").json()["lines"][0]
    m = o.get("/flow-map", params={"order_line_id": line["id"]}).json()
    return line, m["nodes"], m


def mk(o, rid, name="Каркас", items=(), per_item=1):
    r = o.post("/nodes", json={"routing_id": rid, "name": name, "per_item": per_item, "items": [{"operation_id": i, "qty": q} for i, q in items]})
    assert r.status_code == 201, r.text
    return r.json()


def done_of(o, oid):
    m = o.get("/flow-map", params={"order_line_id": oid}).json()
    return {n["id"]: n["done"] for n in m["nodes"]}, m


def test_node_crud_and_validation(full_org):
    o = full_org
    line, ops, _ = setup(o)
    a, b = ops[0], ops[1]
    n = mk(o, line["routing_id"], items=[(a["id"], 2), (b["id"], 1)])
    assert n["name"] == "Каркас" and sorted((i["operation_id"], i["qty"]) for i in n["items"]) == sorted([(a["id"], 2), (b["id"], 1)])
    assert o.post("/nodes", json={"routing_id": line["routing_id"], "name": "каркас", "items": []}).status_code == 409       # название — без учёта регистра
    assert o.post("/nodes", json={"routing_id": line["routing_id"], "name": "Х", "items": [{"operation_id": a["id"], "qty": 1}, {"operation_id": a["id"], "qty": 2}]}).status_code == 422
    assert o.post("/nodes", json={"routing_id": line["routing_id"], "name": "Х", "items": [{"operation_id": 99999, "qty": 1}]}).status_code == 422
    r = o.patch(f"/nodes/{n['id']}", json={"name": "Рама", "per_item": 2, "items": [{"operation_id": a["id"], "qty": 5}]})
    assert r.status_code == 200 and r.json()["name"] == "Рама" and r.json()["per_item"] == 2 and len(r.json()["items"]) == 1
    groups = o.get("/flow-map", params={"routing_id": line["routing_id"]}).json()["groups"]
    assert [g["name"] for g in groups] == ["Рама"]
    assert o.delete(f"/nodes/{n['id']}").status_code == 204
    assert o.get("/flow-map", params={"routing_id": line["routing_id"]}).json()["groups"] == []


def test_node_fact_marks_operations_and_leaves_larger_done_alone(full_org):
    o = full_org
    line, ops, _ = setup(o)
    a, b = ops[0], ops[1]
    oid, ra, rb = line["id"], a["required"], b["required"]
    # по узлу на 1 «узел» нужно: A — ровно per_item (чтобы Q узлов покрыли потребность), B — столько же
    qa, qb = a["per_item"], b["per_item"]
    node = mk(o, line["routing_id"], items=[(a["id"], qa), (b["id"], qb)])
    pre = min(ra, 3 * qa + 5)                                              # по A уже сделано отдельно — больше, чем даст узел
    ok = o.post("/facts/order", json={"fact_date": TODAY.isoformat(), "order_line_id": oid, "operation_id": a["id"], "qty": pre})
    assert ok.status_code == 200, ok.text
    k = 3
    r = o.post(f"/nodes/{node['id']}/fact", json={"order_line_id": oid, "fact_date": TODAY.isoformat(), "qty": k})
    assert r.status_code == 200, r.text
    d, _ = done_of(o, oid)
    cover_a, cover_b = min(k * qa, ra), min(k * qb, rb)
    assert math.isclose(d[a["id"]], max(pre, cover_a), abs_tol=1e-6)        # больше выполнено — не трогаем
    assert math.isclose(d[b["id"]], cover_b, abs_tol=1e-6)                  # остальное доведено до нужного количества
    # повторный ввод за тот же день заменяет значение
    r = o.post(f"/nodes/{node['id']}/fact", json={"order_line_id": oid, "fact_date": TODAY.isoformat(), "qty": 1})
    assert r.json()["replaced"] is True and r.json()["previous_qty"] == k
    d, m = done_of(o, oid)
    assert math.isclose(d[b["id"]], min(qb, rb), abs_tol=1e-6)
    g = next(g for g in m["groups"] if g["id"] == node["id"])
    assert g["done_raw"] == 1 and g["required"] == math.ceil(line["qty"]) and g["facts"][0]["qty"] == 1
    # отмена снимает только добавленное узлом: A возвращается к тому, что внесено отдельно, B — к нулю
    nfid = g["facts"][0]["id"]
    assert o.delete(f"/nodes/facts/{nfid}").status_code == 200
    d, _ = done_of(o, oid)
    assert math.isclose(d[a["id"]], pre, abs_tol=1e-6) and d[b["id"]] == 0


def test_node_fact_rules(full_org):
    o = full_org
    line, ops, _ = setup(o)
    a = ops[0]
    oid = line["id"]
    node = mk(o, line["routing_id"], items=[(a["id"], 100)])                # заведомо больше потребности операции
    big = line["qty"] * 3
    assert o.post(f"/nodes/{node['id']}/fact", json={"order_line_id": oid, "fact_date": TODAY.isoformat(), "qty": big}).status_code == 422   # узлов больше нужного — нужен комментарий
    r = o.post(f"/nodes/{node['id']}/fact", json={"order_line_id": oid, "fact_date": TODAY.isoformat(), "qty": line["qty"], "note": "с запасом"})
    assert r.status_code == 200 and r.json()["capped"] == [a["name"]]
    d, _ = done_of(o, oid)
    assert d[a["id"]] == a["required"]                                       # больше потребности операции не отмечается
    assert o.post(f"/nodes/{node['id']}/fact", json={"order_line_id": oid, "fact_date": (TODAY + timedelta(days=1)).isoformat(), "qty": 1}).status_code == 422
    assert o.post(f"/nodes/{node['id']}/fact", "technologist", json={"order_line_id": oid, "fact_date": TODAY.isoformat(), "qty": 1}).status_code == 403
    assert o.delete(f"/nodes/{node['id']}").status_code == 409               # есть факт по узлу
    empty = mk(o, line["routing_id"], name="Пустой")
    assert o.post(f"/nodes/{empty['id']}/fact", json={"order_line_id": oid, "fact_date": TODAY.isoformat(), "qty": 1}).status_code == 422
    # факт за прошедший день
    y = (TODAY - timedelta(days=4)).isoformat()
    n2 = mk(o, line["routing_id"], name="Другой", items=[(ops[1]["id"], ops[1]["per_item"])])
    assert o.post(f"/nodes/{n2['id']}/fact", json={"order_line_id": oid, "fact_date": y, "qty": 1}).status_code == 200


def test_node_import_from_file_rows(full_org):
    o = full_org
    line, ops, _ = setup(o)
    rid = line["routing_id"]
    a, b = ops[0], ops[1]
    rows = [{"node": "Дверь", "operation": a["name"], "qty": "2", "per_item": "2"}, {"node": "Дверь", "operation": b["name"].upper(), "qty": "1,5", "per_item": ""},
            {"node": "Полка", "operation": a["name"], "qty": "4", "per_item": ""}]
    r = o.post("/nodes/import", json={"routing_id": rid, "rows": rows, "dry_run": True}).json()
    assert r["errors"] == [] and r["created"] == 2 and o.get("/flow-map", params={"routing_id": rid}).json()["groups"] == []
    r = o.post("/nodes/import", json={"routing_id": rid, "rows": rows}).json()
    assert r["errors"] == [] and r["created"] == 2
    g = {x["name"]: x for x in o.get("/flow-map", params={"routing_id": rid}).json()["groups"]}
    assert g["Дверь"]["per_item"] == 2 and [i["qty"] for i in g["Дверь"]["items"]] == [2, 1.5] and len(g["Полка"]["items"]) == 1
    # повторная загрузка заменяет состав узла
    r = o.post("/nodes/import", json={"routing_id": rid, "rows": [{"node": "дверь", "operation": b["name"], "qty": "7"}]}).json()
    assert r["errors"] == [] and r["updated"] == 1
    g = {x["name"]: x for x in o.get("/flow-map", params={"routing_id": rid}).json()["groups"]}
    assert [(i["name"], i["qty"]) for i in g["Дверь"]["items"]] == [(b["name"], 7)]
    # ошибки: ничего не загружается
    bad = [{"node": "Н", "operation": "нет такой", "qty": "1"}, {"node": "", "operation": a["name"], "qty": "1"}, {"node": "Н", "operation": a["name"], "qty": "0"},
           {"node": "Н", "operation": a["name"], "qty": "abc"}, {"node": "Н", "operation": a["name"], "qty": "1"}, {"node": "Н", "operation": a["name"], "qty": "2"}]
    r = o.post("/nodes/import", json={"routing_id": rid, "rows": bad}).json()
    assert [e["row"] for e in r["errors"]] == [1, 2, 3, 4, 6]
    assert "Н" not in {x["name"] for x in o.get("/flow-map", params={"routing_id": rid}).json()["groups"]}


def test_nodes_copied_to_new_routing_version(full_org):
    o = full_org
    line, ops, _ = setup(o)
    mk(o, line["routing_id"], items=[(ops[0]["id"], 2), (ops[1]["id"], 3)])
    pid = next(p for p in o.get("/products").json()["items"] if p["name"] == line["product"])["id"]
    r = o.post(f"/products/{pid}/routings")
    assert r.status_code == 201, r.text
    new = r.json()
    g = o.get("/flow-map", params={"routing_id": new["id"]}).json()["groups"]
    assert len(g) == 1 and g[0]["name"] == "Каркас" and sorted(i["qty"] for i in g[0]["items"]) == [2, 3]
