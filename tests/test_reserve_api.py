import pytest
from fastapi.testclient import TestClient

from app import app
from database.manager import db_manager
from tests.helpers import auth_header, login_ready

client = TestClient(app)
YEAR = 2098
BASE = f"/api/v1/power/outage/{YEAR}"


def _cleanup() -> None:
    db_manager.execute("DELETE FROM reserve_scenario WHERE year = :y", {"y": YEAR})
    db_manager.execute("DELETE FROM outage_repo WHERE plan_year = :y", {"y": YEAR})


@pytest.fixture(scope="module")
def env():
    _cleanup()
    admin = auth_header(login_ready(client, "admin"))
    power = auth_header(login_ready(client, "power01"))
    data = auth_header(login_ready(client, "data01"))
    created = client.post("/api/v1/power/outage/repos", headers=admin, json={"plan_year": YEAR})
    if created.status_code not in (200, 400):
        raise AssertionError(created.text)
    yield {"admin": admin, "power": power, "data": data}
    _cleanup()


def _demand(**part):
    row = {
        "effective_from": "2098-01-01",
        "effective_to": "2099-01-01",
        "day_load_mw": 1000,
        "night_load_mw": 800,
        "day_solar_mw": 100,
        "night_solar_mw": 0,
        "day_wind_mw": 40,
        "night_wind_mw": 30,
    }
    row.update(part)
    return row


def test_data_role_cannot_edit(env):
    res = client.post(f"{BASE}/reserve-scenarios", headers=env["data"], json={"name": "基準"})
    assert res.status_code == 403


def test_scenario_crud_copy_and_overlap(env):
    created = client.post(
        f"{BASE}/reserve-scenarios",
        headers=env["power"],
        json={"name": "基準", "note": "測試", "default_threshold_pct": 10},
    )
    assert created.status_code == 200, created.text
    sid = created.json()["data"]["scenario_id"]

    saved = client.put(
        f"{BASE}/reserve-scenarios/{sid}",
        headers=env["power"],
        json={
            "name": "基準",
            "note": "測試",
            "default_threshold_pct": 10,
            "demand": [_demand()],
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()["data"]
    assert body["demand"][0]["day_load_mw"] == 1000
    assert "adjustments" not in body

    overlap = client.put(
        f"{BASE}/reserve-scenarios/{sid}",
        headers=env["power"],
        json={
            "name": "基準",
            "demand": [_demand(), _demand(effective_from="2098-06-01", effective_to="2098-09-01")],
        },
    )
    assert overlap.status_code == 400
    assert overlap.json()["error_code"] == "PERIOD_OVERLAP"

    copied = client.post(
        f"{BASE}/reserve-scenarios",
        headers=env["power"],
        json={"name": "高負載", "copy_from": sid},
    )
    assert copied.status_code == 200, copied.text
    copy_id = copied.json()["data"]["scenario_id"]
    detail = client.get(f"{BASE}/reserve-scenarios/{copy_id}", headers=env["power"]).json()["data"]
    assert detail["demand"][0]["day_solar_mw"] == 100
    assert "adjustments" not in detail

    listed = client.get(f"{BASE}/reserve-scenarios", headers=env["power"]).json()["data"]
    assert {s["name"] for s in listed} >= {"基準", "高負載"}

    gone = client.delete(f"{BASE}/reserve-scenarios/{copy_id}", headers=env["power"])
    assert gone.status_code == 200
    missing = client.get(f"{BASE}/reserve-scenarios/{copy_id}", headers=env["power"])
    assert missing.status_code == 404


def test_reserve_compute_with_workspace_blocks(env):
    listed = client.get(f"{BASE}/reserve-scenarios", headers=env["admin"]).json()["data"]
    sid = next(s["scenario_id"] for s in listed if s["name"] == "基準")
    units = client.get(f"/api/v1/power/outage/repos/{YEAR}/units", headers=env["admin"]).json()["data"]
    target = next(u for u in units if u.get("schedulable") and u["periods"])
    empty = client.post(f"{BASE}/reserve", headers=env["admin"], json={"scenario_id": sid, "blocks": []})
    assert empty.status_code == 200, empty.text
    day0 = next(d for d in empty.json()["data"]["days"] if d["date"] == "2098-03-01")
    assert day0["missing"] is False
    base_units = day0["day"]["units_mw"]

    blocked = client.post(
        f"{BASE}/reserve",
        headers=env["admin"],
        json={
            "scenario_id": sid,
            "blocks": [
                {
                    "block_id": "t1",
                    "unit_id": target["unit_id"],
                    "start": "2098-03-01",
                    "end": "2098-03-05",
                    "outage_mw": None,
                    "note": "",
                }
            ],
            "adjustments": [
                {
                    "adj_id": "adj1",
                    "name": "民營電廠",
                    "start": "2098-03-01",
                    "end": "2098-03-05",
                    "day_mw": 80,
                    "night_mw": 60,
                    "note": "",
                }
            ],
        },
    )
    assert blocked.status_code == 200, blocked.text
    day1 = next(d for d in blocked.json()["data"]["days"] if d["date"] == "2098-03-01")
    assert day1["day"]["units_mw"] < base_units
    assert any(o["unit_id"] == target["unit_id"] for o in day1["outages"])
    assert day1["day"]["adjustments"] == [{"name": "民營電廠", "mw": 80}]
    assert day1["night"]["adjustments"] == [{"name": "民營電廠", "mw": 60}]

    head = client.post(f"{BASE}/reserve", headers=env["admin"], json={"scenario_id": sid})
    assert head.status_code == 200, head.text
    assert head.json()["data"]["commit_id"]
