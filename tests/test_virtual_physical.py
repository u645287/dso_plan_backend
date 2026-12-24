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


def test_virtual_capacity_sums_physical_units(env):
    admin, plant, fuels, types = env["admin"], env["plant"], env["fuels"], env["types"]
    created = client.post(
        "/api/v1/power/units",
        headers=admin,
        json={
            "plant_id": plant["plant_id"],
            "unit_code": "TST_VP1",
            "unit_name": "TST_VP1",
            "tech_type_id": types["ccgt"]["tech_type_id"],
            "elec_ids": ["VP1001"],
            "periods": [_period(fuels["gas"]["fuel_id"])],
        },
    )
    assert created.status_code == 200, created.text
    unit = created.json()["data"]
    assert unit["capacity_mw"] is None
    assert unit["elec_ids"] == ["VP1001"]
    gt = client.post(
        f"/api/v1/power/units/{unit['unit_id']}/physical-units",
        headers=admin,
        json={
            "physical_code": "TST_VP1GT",
            "physical_name": "GT",
            "tech_type_id": types["gt"]["tech_type_id"],
            "periods": [_period(fuels["gas"]["fuel_id"], 80)],
        },
    )
    st = client.post(
        f"/api/v1/power/units/{unit['unit_id']}/physical-units",
        headers=admin,
        json={
            "physical_code": "TST_VP1ST",
            "physical_name": "ST",
            "tech_type_id": types["st"]["tech_type_id"],
            "periods": [_period(fuels["gas"]["fuel_id"], 40)],
        },
    )
    assert gt.status_code == 200, gt.text
    assert st.status_code == 200, st.text
    listed = next(u for u in client.get("/api/v1/power/units", headers=admin).json()["data"] if u["unit_id"] == unit["unit_id"])
    assert listed["capacity_mw"] == 120
    assert {p["physical_code"] for p in listed["physical_units"]} == {"TST_VP1GT", "TST_VP1ST"}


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
