import pytest
from fastapi.testclient import TestClient

from app import app
from database.manager import db_manager
from tests.helpers import auth_header, login_ready

client = TestClient(app)
YEAR = 2099
BASE = f"/api/v1/power/outage/repos/{YEAR}"


def _cleanup() -> None:
    db_manager.execute("DELETE FROM outage_repo WHERE plan_year = :y", {"y": YEAR})
    db_manager.execute("DELETE FROM unit WHERE unit_code LIKE 'TST_%'")
    db_manager.execute("DELETE FROM plant WHERE plant_code LIKE 'TST_%'")


@pytest.fixture(scope="module")
def env():
    _cleanup()
    admin = auth_header(login_ready(client, "admin"))
    power = auth_header(login_ready(client, "power01"))
    data = auth_header(login_ready(client, "data01"))
    fuels = {f["fuel_code"]: f for f in client.get("/api/v1/power/fuels", headers=admin).json()["data"]}
    plant = client.post(
        "/api/v1/power/plants",
        headers=admin,
        json={"plant_code": "TST_P", "plant_name": "測試電廠", "ownership": "own", "periods": [{"effective_from": "2090-01-01"}]},
    ).json()["data"]

    def unit(code, fuel, periods, secondary=None):
        stamped = [
            {
                **p,
                "primary_fuel_id": fuels[fuel]["fuel_id"],
                "secondary_fuel_id": fuels[secondary]["fuel_id"] if secondary else None,
            }
            for p in periods
        ]
        res = client.post(
            "/api/v1/power/units",
            headers=admin,
            json={
                "plant_id": plant["plant_id"],
                "unit_code": code,
                "unit_name": code,
                "periods": stamped,
            },
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["periods"][0]["primary_fuel_id"] == fuels[fuel]["fuel_id"]
        assert data["periods"][0]["secondary_fuel_name"] == (fuels[secondary]["fuel_name"] if secondary else None)
        phys = client.post(
            f"/api/v1/power/units/{data['unit_id']}/physical-units",
            headers=admin,
            json={"physical_code": code, "physical_name": code, "periods": stamped},
        )
        assert phys.status_code == 200, phys.text
        return data["unit_id"], phys.json()["data"]["physical_unit_id"]

    vu1, u1 = unit("TST_U1", "gas", [{"effective_from": "2098-06-01", "status": "commercial", "capacity_mw": 500}])
    vu2, u2 = unit(
        "TST_U2",
        "coal",
        [{"effective_from": "2099-01-01", "effective_to": "2099-07-01", "status": "test", "capacity_mw": 300}],
        secondary="biomass",
    )
    vu3, u3 = unit("TST_W", "wind", [{"effective_from": "2099-01-01", "status": "commercial", "capacity_mw": 50}])
    pending = client.post(
        "/api/v1/power/units",
        headers=admin,
        json={
            "plant_id": plant["plant_id"],
            "unit_code": "TST_PND",
            "unit_name": "TST_PND",
            "review_pending": True,
            "periods": [
                {
                    "effective_from": "2099-01-01",
                    "status": "commercial",
                    "capacity_mw": 200,
                    "primary_fuel_id": fuels["gas"]["fuel_id"],
                }
            ],
        },
    )
    assert pending.status_code == 200, pending.text
    vu4 = pending.json()["data"]["unit_id"]
    p4 = client.post(
        f"/api/v1/power/units/{vu4}/physical-units",
        headers=admin,
        json={
            "physical_code": "TST_PND",
            "physical_name": "TST_PND",
            "periods": [
                {
                    "effective_from": "2099-01-01",
                    "status": "commercial",
                    "capacity_mw": 200,
                    "primary_fuel_id": fuels["gas"]["fuel_id"],
                }
            ],
        },
    )
    assert p4.status_code == 200, p4.text
    u4 = p4.json()["data"]["physical_unit_id"]
    metered = client.post(
        "/api/v1/power/units",
        headers=admin,
        json={
            "plant_id": plant["plant_id"],
            "unit_code": "TST_M",
            "unit_name": "TST_M",
            "elec_ids": ["10000000001", "10000000002"],
            "periods": [
                {
                    "effective_from": "2099-01-01",
                    "status": "commercial",
                    "capacity_mw": 10,
                    "primary_fuel_id": fuels["gas"]["fuel_id"],
                }
            ],
        },
    )
    assert metered.status_code == 200, metered.text
    assert metered.json()["data"]["elec_ids"] == ["10000000001", "10000000002"]
    clash = client.post(
        "/api/v1/power/units",
        headers=admin,
        json={
            "plant_id": plant["plant_id"],
            "unit_code": "TST_M2",
            "unit_name": "TST_M2",
            "elec_ids": ["10000000001"],
            "periods": [
                {
                    "effective_from": "2099-01-01",
                    "status": "commercial",
                    "capacity_mw": 10,
                    "primary_fuel_id": fuels["gas"]["fuel_id"],
                }
            ],
        },
    )
    assert clash.status_code == 400
    yield {
        "admin": admin,
        "power": power,
        "data": data,
        "fuels": fuels,
        "plant": plant,
        "u1": u1,
        "u2": u2,
        "u3": u3,
        "u4": u4,
        "vu1": vu1,
    }
    _cleanup()


def blk(bid, unit, start, end, mw=None, note=""):
    return {"block_id": bid, "unit_id": unit, "start": start, "end": end, "outage_mw": mw, "note": note}


def ws(h):
    return client.get(f"{BASE}/workspace", headers=h).json()["data"]


def adj(aid, name, start, end, day_mw=0, night_mw=0, note=""):
    return {"adj_id": aid, "name": name, "start": start, "end": end, "day_mw": day_mw, "night_mw": night_mw, "note": note}


def save(h, blocks, adjustments=None):
    state = ws(h)
    body = {"base_commit_id": state["base_commit_id"], "blocks": blocks}
    if adjustments is not None:
        body["adjustments"] = adjustments
    res = client.put(f"{BASE}/workspace", headers=h, json=body)
    assert res.status_code == 200, res.text
    return res.json()["data"]


def commit(h, message="m"):
    state = ws(h)
    return client.post(f"{BASE}/commit", headers=h, json={"message": message, "expected_head": state["head_commit_id"]})


def test_unit_rules(env):
    admin = env["admin"]
    res = client.post(
        "/api/v1/power/units",
        headers=admin,
        json={
            "plant_id": env["plant"]["plant_id"],
            "unit_code": "TST_BAD",
            "unit_name": "bad",
            "periods": [
                {
                    "effective_from": "2080-01-01",
                    "status": "test",
                    "capacity_mw": 1,
                    "primary_fuel_id": env["fuels"]["gas"]["fuel_id"],
                    "secondary_fuel_id": env["fuels"]["oil"]["fuel_id"],
                }
            ],
        },
    )
    assert res.json()["error_code"] == "UNIT_OUT_OF_PLANT"
    res = client.post(
        "/api/v1/power/units",
        headers=admin,
        json={
            "plant_id": env["plant"]["plant_id"],
            "unit_code": "TST_BAD",
            "unit_name": "bad",
            "periods": [
                {
                    "effective_from": "2090-01-01",
                    "status": "commercial",
                    "capacity_mw": 1,
                    "primary_fuel_id": env["fuels"]["gas"]["fuel_id"],
                    "secondary_fuel_id": env["fuels"]["gas"]["fuel_id"],
                }
            ],
        },
    )
    assert res.json()["error_code"] == "SECONDARY_SAME_AS_PRIMARY"
    units = {u["unit_id"]: u for u in client.get("/api/v1/power/units", headers=admin).json()["data"]}
    assert units[env["vu1"]]["periods"][0]["secondary_fuel_id"] is None
    assert units[env["vu1"]]["periods"][0]["secondary_fuel_name"] is None
    assert units[env["vu1"]]["physical_units"][0]["capacity_mw"] == 500
    assert len(units[env["vu1"]]["physical_units"]) == 1
    assert client.get("/api/v1/power/units", headers=env["data"]).status_code == 403
    assert client.get("/api/v1/power/outage/repos", headers=env["data"]).status_code == 403


def test_outage_flow(env):
    admin, power = env["admin"], env["power"]
    u1, u2, u3 = env["u1"], env["u2"], env["u3"]
    assert client.post("/api/v1/power/outage/repos", headers=power, json={"plan_year": YEAR}).status_code == 200

    units = {u["unit_id"]: u for u in client.get(f"{BASE}/units", headers=power).json()["data"]}
    assert units[u1]["schedulable"] and not units[u3]["schedulable"]
    assert not units[env["u4"]]["schedulable"]
    blocked = save(power, [blk("pnd", env["u4"], "2099-02-01", "2099-03-01")])
    assert any(i["code"] == "REVIEW_PENDING" for i in blocked["issues"])
    save(power, [])

    save(power, [blk("a", u1, "2099-02-01", "2099-03-01")])
    assert commit(power).json()["error_code"] == "APPROVE_REQUIRED"
    head = ws(power)["base_commit_id"]
    assert client.post(f"{BASE}/branches", headers=power, json={"name": "p1", "commit_id": head}).status_code == 200
    assert client.post(f"{BASE}/checkout", headers=power, json={"branch": "p1"}).json()["error_code"] == "CHECKOUT_DIRTY"
    client.post(f"{BASE}/workspace/discard", headers=power)
    assert client.post(f"{BASE}/checkout", headers=power, json={"branch": "p1"}).status_code == 200

    # 同一帳號兩個視窗：較舊版本不可覆蓋或 commit
    tab = ws(power)
    newer = client.put(
        f"{BASE}/workspace",
        headers=power,
        json={"base_commit_id": tab["base_commit_id"], "blocks": [], "expected_version": tab["updated_at"]},
    )
    assert newer.status_code == 200
    res = client.put(
        f"{BASE}/workspace",
        headers=power,
        json={"base_commit_id": tab["base_commit_id"], "blocks": [], "expected_version": tab["updated_at"]},
    )
    assert res.json()["error_code"] == "WORKSPACE_STALE"
    res = client.post(
        f"{BASE}/commit",
        headers=power,
        json={"message": "x", "expected_head": tab["head_commit_id"], "expected_version": tab["updated_at"]},
    )
    assert res.json()["error_code"] == "WORKSPACE_STALE"

    save(power, [blk("w", u3, "2099-02-01", "2099-03-01")])
    assert commit(power).json()["error_code"] == "INVALID_BLOCKS"
    save(power, [blk("a", u1, "2099-02-01", "2099-03-01", mw=150, note="GT1")])
    saved_adj = save(
        power,
        [blk("a", u1, "2099-02-01", "2099-03-01", mw=150, note="GT1")],
        [adj("m1", "民營", "2099-02-01", "2099-03-01", 50, -10)],
    )
    assert saved_adj["dirty"] is True
    assert saved_adj["adjustments"][0]["name"] == "民營"
    overlap = save(
        power,
        [blk("a", u1, "2099-02-01", "2099-03-01", mw=150, note="GT1")],
        [adj("m1", "民營", "2099-02-01", "2099-03-01", 50, -10), adj("m2", "民營", "2099-02-15", "2099-03-10", 20, 20)],
    )
    assert any(i.get("adj_id") == "m1" and i["code"] == "OVERLAP" for i in overlap["issues"])
    assert commit(power).json()["error_code"] == "INVALID_BLOCKS"
    save(
        power,
        [blk("a", u1, "2099-02-01", "2099-03-01", mw=150, note="GT1")],
        [adj("m1", "民營", "2099-02-01", "2099-03-01", 50, -10)],
    )
    assert commit(power, "p1 第一版").status_code == 200
    detail = client.get(f"{BASE}/commits/{ws(power)['base_commit_id']}", headers=power).json()["data"]
    assert detail["adjustments"][0]["day_mw"] == 50

    # BRANCH_MOVED：admin 先在 p1 commit，power01 再 commit 要先更新
    client.post(f"{BASE}/checkout", headers=admin, json={"branch": "p1"})
    save(admin, [blk("a", u1, "2099-02-01", "2099-03-01", mw=150, note="GT1"), blk("b", u2, "2099-04-01", "2099-05-01")])
    assert commit(admin, "admin 加 b").status_code == 200
    stale = ws(power)
    save(power, [blk("a", u1, "2099-02-01", "2099-03-10", mw=150, note="GT1")])
    res = client.post(f"{BASE}/commit", headers=power, json={"message": "x", "expected_head": stale["base_commit_id"]})
    assert res.json()["error_code"] == "BRANCH_MOVED"
    updated = client.post(f"{BASE}/update", headers=power).json()["data"]
    assert updated["conflicts"] == [] and {b["block_id"] for b in updated["blocks"]} == {"a", "b"}
    assert commit(power, "延長 a").status_code == 200

    # main 快轉合併 p1
    client.post(f"{BASE}/workspace/discard", headers=admin)
    client.post(f"{BASE}/checkout", headers=admin, json={"branch": "main"})
    assert client.post(f"{BASE}/merge", headers=power, json={"source": "main"}).json()["error_code"] == "ALREADY_UP_TO_DATE"
    merged = client.post(f"{BASE}/merge", headers=admin, json={"source": "p1"}).json()["data"]
    assert merged["fast_forward"] is True
    ff_head = merged["base_commit_id"]

    # 衝突合併：兩邊改同一方塊
    save(power, [blk("a", u1, "2099-02-05", "2099-03-10", mw=150, note="GT1"), blk("b", u2, "2099-04-01", "2099-05-01")])
    assert commit(power, "p1 改 a").status_code == 200
    save(admin, [blk("a", u1, "2099-02-20", "2099-03-10", mw=150, note="GT1"), blk("b", u2, "2099-04-01", "2099-05-01")])
    assert commit(admin, "main 改 a").status_code == 200
    state = client.post(f"{BASE}/merge", headers=admin, json={"source": "p1"}).json()["data"]
    assert [c["kind"] for c in state["conflicts"]] == ["block"]
    assert commit(admin).json()["error_code"] == "CONFLICTS_PENDING"
    cid = state["conflicts"][0]["conflict_id"]
    client.post(f"{BASE}/resolve", headers=admin, json={"choices": {cid: "theirs"}})
    assert commit(admin, "合併 p1").status_code == 200
    log = client.get(f"{BASE}/log", headers=power).json()["data"]
    merge_commit = next(c for c in log["commits"] if c["message"] == "合併 p1")
    assert len(merge_commit["parents"]) == 2

    # revert
    state = client.post(f"{BASE}/revert", headers=admin, json={"commit_id": merge_commit["commit_id"]}).json()["data"]
    assert state["dirty"]
    assert commit(admin, "還原合併").status_code == 200

    # reset 與 reflog、tag 權限
    assert client.post(f"{BASE}/reset", headers=power, json={"branch": "main", "commit_id": ff_head}).status_code == 403
    assert client.post(f"{BASE}/tags", headers=power, json={"name": "v1", "commit_id": ff_head}).status_code == 403
    assert client.post(f"{BASE}/reset", headers=admin, json={"branch": "main", "commit_id": ff_head}).status_code == 200
    assert client.post(f"{BASE}/tags", headers=admin, json={"name": "v1", "commit_id": ff_head}).status_code == 200
    log = client.get(f"{BASE}/log", headers=power).json()["data"]
    assert any(c["dangling"] for c in log["commits"])
    assert log["reflog"][0]["action"] == "reset"

    detail = client.get(f"{BASE}/commits/{ff_head}", headers=power).json()["data"]
    assert detail["issues"] == []
    diff = client.get(f"{BASE}/diff", headers=power, params={"a": log["commits"][-1]["commit_id"], "b": ff_head}).json()["data"]
    assert {c["kind"] for c in diff["changes"]} == {"add"}
    assert diff["a"]["issues"] == [] and isinstance(diff["b"]["issues"], list)

    # 刪除限制
    assert client.delete(f"/api/v1/power/physical-units/{u1}", headers=admin).json()["error_code"] == "UNIT_IN_USE"
    assert client.delete(f"/api/v1/power/units/{env['vu1']}", headers=admin).json()["error_code"] == "UNIT_IN_USE"
    assert client.delete(f"/api/v1/power/plants/{env['plant']['plant_id']}", headers=admin).json()["error_code"] == "PLANT_IN_USE"
    gas = env["fuels"]["gas"]["fuel_id"]
    assert client.delete(f"/api/v1/power/fuels/{gas}", headers=admin).json()["error_code"] == "FUEL_IN_USE"
