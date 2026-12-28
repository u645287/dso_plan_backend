import pytest
from fastapi.testclient import TestClient

from app import app
from database.manager import db_manager
from tests.helpers import auth_header, login_ready

client = TestClient(app)


def _cleanup() -> None:
    db_manager.execute("DELETE FROM unit WHERE unit_code LIKE 'TST_VP%'")
    db_manager.execute("DELETE FROM plant WHERE plant_code LIKE 'TST_VP%'")


@pytest.fixture
def env():
    _cleanup()
    admin = auth_header(login_ready(client, "admin"))
    fuels = {f["fuel_code"]: f for f in client.get("/api/v1/power/fuels", headers=admin).json()["data"]}
    types = {t["type_code"]: t for t in client.get("/api/v1/power/tech-types", headers=admin).json()["data"]}
    plant = client.post(
        "/api/v1/power/plants",
        headers=admin,
        json={"plant_code": "TST_VP", "plant_name": "虛擬實體測試廠", "periods": [{"effective_from": "2020-01-01"}]},
    ).json()["data"]
    yield {"admin": admin, "fuels": fuels, "types": types, "plant": plant}
    _cleanup()


def _period(fuel_id: int, capacity=None):
    row = {
        "effective_from": "2020-01-01",
        "status": "commercial",
        "primary_fuel_id": fuel_id,
    }
    if capacity is not None:
        row["capacity_mw"] = capacity
    return row


def _type_id(types: dict, *codes: str) -> int:
    for code in codes:
        if code in types:
            return types[code]["tech_type_id"]
    raise AssertionError(f"missing tech type {codes}")


def test_virtual_capacity_sums_physical_units(env):
    admin, plant, fuels, types = env["admin"], env["plant"], env["fuels"], env["types"]
    created = client.post(
        "/api/v1/power/units",
        headers=admin,
        json={
            "plant_id": plant["plant_id"],
            "unit_code": "TST_VP1",
            "unit_name": "TST_VP1",
            "tech_type_id": _type_id(types, "ccgt", "CC"),
            "elec_ids": ["VP1001"],
        },
    )
    assert created.status_code == 200, created.text
    unit = created.json()["data"]
    assert unit["capacity_mw"] is None
    assert unit["elec_ids"] == ["VP1001"]
    assert unit["periods"] == []
    gt = client.post(
        f"/api/v1/power/units/{unit['unit_id']}/physical-units",
        headers=admin,
        json={
            "physical_code": "TST_VP1GT",
            "physical_name": "GT",
            "tech_type_id": _type_id(types, "gt", "GT"),
            "periods": [_period(fuels["gas"]["fuel_id"], 80)],
        },
    )
    st = client.post(
        f"/api/v1/power/units/{unit['unit_id']}/physical-units",
        headers=admin,
        json={
            "physical_code": "TST_VP1ST",
            "physical_name": "ST",
            "tech_type_id": _type_id(types, "st", "ST"),
            "periods": [_period(fuels["gas"]["fuel_id"], 40)],
        },
    )
    assert gt.status_code == 200, gt.text
    assert st.status_code == 200, st.text
    listed = next(u for u in client.get("/api/v1/power/units", headers=admin).json()["data"] if u["unit_id"] == unit["unit_id"])
    assert listed["capacity_mw"] == 120
    assert {p["physical_code"] for p in listed["physical_units"]} == {"TST_VP1GT", "TST_VP1ST"}


def test_save_virtual_and_physical_units_together(env):
    admin, plant, fuels = env["admin"], env["plant"], env["fuels"]
    gas = fuels["gas"]["fuel_id"]
    base = {"plant_id": plant["plant_id"], "unit_code": "TST_VP2", "unit_name": "TST_VP2"}

    def physical(code, capacity=50, start="2020-01-01"):
        return {
            "physical_code": code,
            "physical_name": code,
            "periods": [{**_period(gas, capacity), "effective_from": start}],
        }

    failed = client.post(
        "/api/v1/power/units/with-physical",
        headers=admin,
        json={"unit": base, "physical_units": [physical("TST_VP2A"), physical("TST_VP2B", start="2019-01-01")]},
    )
    assert failed.status_code == 400, failed.text
    assert failed.json()["error_code"] == "UNIT_OUT_OF_PLANT"
    assert not db_manager.query("SELECT 1 FROM unit WHERE unit_code = 'TST_VP2'")
    assert not db_manager.query("SELECT 1 FROM physical_unit WHERE physical_code LIKE 'TST_VP2%'")

    created = client.post(
        "/api/v1/power/units/with-physical",
        headers=admin,
        json={"unit": base, "physical_units": [physical("TST_VP2A"), physical("TST_VP2B")]},
    )
    assert created.status_code == 200, created.text
    unit = created.json()["data"]
    assert unit["capacity_mw"] == 100
    ids = {p["physical_code"]: p["physical_unit_id"] for p in unit["physical_units"]}
    url = f"/api/v1/power/units/{unit['unit_id']}/with-physical"

    rolled_back = client.patch(
        url,
        headers=admin,
        json={
            "unit": {**base, "unit_name": "changed"},
            "physical_units": [physical("TST_VP2C", start="2019-01-01")],
            "delete_physical_unit_ids": [ids["TST_VP2B"]],
        },
    )
    assert rolled_back.status_code == 400, rolled_back.text
    current = next(
        u for u in client.get("/api/v1/power/units", headers=admin).json()["data"] if u["unit_id"] == unit["unit_id"]
    )
    assert current["unit_name"] == "TST_VP2"
    assert len(current["physical_units"]) == 2

    updated = client.patch(
        url,
        headers=admin,
        json={
            "unit": {**base, "unit_name": "changed"},
            "physical_units": [
                {**physical("TST_VP2A", 70), "physical_unit_id": ids["TST_VP2A"]},
                physical("TST_VP2C", 30),
            ],
            "delete_physical_unit_ids": [ids["TST_VP2B"]],
        },
    )
    assert updated.status_code == 200, updated.text
    result = updated.json()["data"]
    assert result["unit_name"] == "changed"
    assert result["capacity_mw"] == 100
    assert {p["physical_code"] for p in result["physical_units"]} == {"TST_VP2A", "TST_VP2C"}

    foreign = client.post(
        "/api/v1/power/units/with-physical",
        headers=admin,
        json={
            "unit": {**base, "unit_code": "TST_VP3", "unit_name": "TST_VP3"},
            "delete_physical_unit_ids": [ids["TST_VP2A"]],
        },
    )
    assert foreign.status_code == 404, foreign.text
    assert foreign.json()["error_code"] == "PHYSICAL_NOT_FOUND"


def test_update_virtual_unit_code(env):
    admin, plant = env["admin"], env["plant"]
    base = {"plant_id": plant["plant_id"], "unit_code": "TST_VP_CODE1", "unit_name": "TST_VP_CODE1"}
    created = client.post(
        "/api/v1/power/units/with-physical",
        headers=admin,
        json={
            "unit": base,
            "physical_units": [{"physical_code": "TST_VP_CODE_P", "physical_name": "TST_VP_CODE_P", "periods": []}],
        },
    )
    assert created.status_code == 200, created.text
    unit_id = created.json()["data"]["unit_id"]
    other = {**base, "unit_code": "TST_VP_CODE2", "unit_name": "TST_VP_CODE2"}
    assert client.post("/api/v1/power/units", headers=admin, json=other).status_code == 200

    changed = {**base, "unit_code": "TST_VP_Tienlun"}
    saved = client.patch(
        f"/api/v1/power/units/{unit_id}/with-physical", headers=admin, json={"unit": changed}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["unit_code"] == "TST_VP_Tienlun"
    assert saved.json()["data"]["physical_units"][0]["physical_code"] == "TST_VP_CODE_P"

    for suffix, payload in (
        ("", {**base, "unit_code": "TST_VP_CODE2"}),
        ("/with-physical", {"unit": {**base, "unit_code": "TST_VP_CODE2"}}),
    ):
        duplicate = client.patch(f"/api/v1/power/units/{unit_id}{suffix}", headers=admin, json=payload)
        assert duplicate.status_code == 400, duplicate.text
        assert duplicate.json()["error_code"] == "UNIT_EXISTS"

    saved = client.patch(f"/api/v1/power/units/{unit_id}", headers=admin, json=base)
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["unit_code"] == base["unit_code"]


def test_migrated_units_keep_code_meter_and_gdis():
    admin = auth_header(login_ready(client, "admin"))
    units = client.get("/api/v1/power/units", headers=admin).json()["data"]
    cc = next((u for u in units if u["unit_name"] == "台中CC#1"), None)
    assert cc is not None
    assert cc["unit_code"]
    assert isinstance(cc.get("gdis_links"), list)
    one = next((u for u in units if u["unit_name"] == "台中#10"), None)
    if one:
        assert one["unit_code"]
        assert one.get("physical_units")
        assert one["physical_units"][0]["physical_code"] == one["unit_code"]
