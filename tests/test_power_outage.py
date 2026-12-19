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
        res = client.post(
            "/api/v1/power/units",
            headers=admin,
            json={
                "plant_id": plant["plant_id"],
                "unit_code": code,
                "unit_name": code,
                "primary_fuel_id": fuels[fuel]["fuel_id"],
                "secondary_fuel_id": fuels[secondary]["fuel_id"] if secondary else None,
                "periods": periods,
            },
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["secondary_fuel_name"] == (fuels[secondary]["fuel_name"] if secondary else None)
        return data["unit_id"]

    u1 = unit("TST_U1", "gas", [{"effective_from": "2098-06-01", "status": "commercial", "capacity_mw": 500}])
    u2 = unit(
        "TST_U2",
        "coal",
        [{"effective_from": "2099-01-01", "effective_to": "2099-07-01", "status": "test", "capacity_mw": 300}],
        secondary="biomass",
    )
    u3 = unit("TST_W", "wind", [{"effective_from": "2099-01-01", "status": "commercial", "capacity_mw": 50}])
    yield {"admin": admin, "power": power, "data": data, "fuels": fuels, "plant": plant, "u1": u1, "u2": u2, "u3": u3}
    _cleanup()


def blk(bid, unit, start, end, mw=None, note=""):
    return {"block_id": bid, "unit_id": unit, "start": start, "end": end, "outage_mw": mw, "note": note}


def ws(h):
    return client.get(f"{BASE}/workspace", headers=h).json()["data"]


def save(h, blocks):
    state = ws(h)
    res = client.put(f"{BASE}/workspace", headers=h, json={"base_commit_id": state["base_commit_id"], "blocks": blocks})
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
            "primary_fuel_id": env["fuels"]["gas"]["fuel_id"],
            "secondary_fuel_id": env["fuels"]["oil"]["fuel_id"],
            "periods": [{"effective_from": "2080-01-01", "status": "test", "capacity_mw": 1}],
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
            "primary_fuel_id": env["fuels"]["gas"]["fuel_id"],
            "secondary_fuel_id": env["fuels"]["gas"]["fuel_id"],
        },
    )
    assert res.json()["error_code"] == "SECONDARY_SAME_AS_PRIMARY"
    units = {u["unit_id"]: u for u in client.get("/api/v1/power/units", headers=admin).json()["data"]}
    assert units[env["u1"]]["secondary_fuel_id"] is None and units[env["u1"]]["secondary_fuel_name"] is None
    assert client.get("/api/v1/power/units", headers=env["data"]).status_code == 403
    assert client.get("/api/v1/power/outage/repos", headers=env["data"]).status_code == 403


def test_outage_flow(env):
    admin, power = env["admin"], env["power"]
    u1, u2, u3 = env["u1"], env["u2"], env["u3"]
    assert client.post("/api/v1/power/outage/repos", headers=power, json={"plan_year": YEAR}).status_code == 200

    units = {u["unit_id"]: u for u in client.get(f"{BASE}/units", headers=power).json()["data"]}
    assert units[u1]["schedulable"] and not units[u3]["schedulable"]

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
    assert commit(power, "p1 第一版").status_code == 200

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
    assert client.delete(f"/api/v1/power/units/{u1}", headers=admin).json()["error_code"] == "UNIT_IN_USE"
    assert client.delete(f"/api/v1/power/plants/{env['plant']['plant_id']}", headers=admin).json()["error_code"] == "PLANT_IN_USE"
    gas = env["fuels"]["gas"]["fuel_id"]
    assert client.delete(f"/api/v1/power/fuels/{gas}", headers=admin).json()["error_code"] == "FUEL_IN_USE"
