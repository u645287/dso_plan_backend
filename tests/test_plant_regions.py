import pytest
from fastapi.testclient import TestClient

from app import app
from database.manager import db_manager
from tests.helpers import auth_header, login_ready

client = TestClient(app)


@pytest.fixture
def admin():
    db_manager.execute("DELETE FROM management WHERE management_code LIKE 'TST_REGION%'")
    yield auth_header(login_ready(client, "admin"))
    db_manager.execute("DELETE FROM management WHERE management_code LIKE 'TST_REGION%'")


def test_plant_site_and_grid_county(admin):
    data = client.get("/api/v1/power/region-scenarios", headers=admin).json()["data"]
    assert len(data["counties"]) >= 22
    base = {"management_code": "TST_REGION", "management_name": "TST_REGION"}

    created = client.post("/api/v1/power/management", headers=admin, json={**base, "county": "宜蘭縣"})
    assert created.status_code == 200, created.text
    plant = created.json()["data"]
    assert plant["county"] == "宜蘭縣"
    assert plant["grid_county"] == "宜蘭縣"
    assert "region" not in plant
    url = f"/api/v1/power/management/{plant['management_id']}"

    different = {**base, "county": "宜蘭縣", "grid_county": "花蓮縣"}
    for reason in (None, "", "   "):
        res = client.patch(url, headers=admin, json={**different, "grid_county_reason": reason})
        assert res.status_code == 400, res.text
        assert res.json()["error_code"] == "PLANT_GRID_COUNTY_REASON_REQUIRED"

    res = client.patch(url, headers=admin, json={**different, "grid_county_reason": " 引接需要 "})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["grid_county"] == "花蓮縣"
    assert res.json()["data"]["grid_county_reason"] == "引接需要"

    res = client.patch(url, headers=admin, json={**base, "management_name": "TST_REGION_2"})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["grid_county"] == "花蓮縣"
    assert res.json()["data"]["grid_county_reason"] == "引接需要"

    res = client.patch(url, headers=admin, json={**base, "county": "宜蘭縣", "grid_county": "宜蘭縣"})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["grid_county_reason"] is None

    invalid = client.patch(url, headers=admin, json={**base, "county": "不存在縣"})
    assert invalid.status_code == 400
    assert invalid.json()["error_code"] == "PLANT_COUNTY_INVALID"

    res = client.patch(url, headers=admin, json={**base, "county": None, "grid_county": None})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["county"] is None


def test_update_management_code(admin):
    first = client.post(
        "/api/v1/power/management", headers=admin,
        json={"management_code": "TST_REGION", "management_name": "TST_REGION", },
    ).json()["data"]
    second = client.post(
        "/api/v1/power/management", headers=admin,
        json={"management_code": "TST_REGION_2", "management_name": "TST_REGION_2", },
    )
    assert second.status_code == 200, second.text
    url = f"/api/v1/power/management/{first['management_id']}"

    duplicate = client.patch(url, headers=admin, json={"management_code": "TST_REGION_2", "management_name": "TST_REGION", })
    assert duplicate.status_code == 400, duplicate.text
    assert duplicate.json()["error_code"] == "PLANT_EXISTS"

    res = client.patch(url, headers=admin, json={"management_code": "TST_REGION_NEW", "management_name": "TST_REGION", })
    assert res.status_code == 200, res.text
    assert res.json()["data"]["management_code"] == "TST_REGION_NEW"
    assert res.json()["data"]["management_id"] == first["management_id"]


def test_manage_region_scenarios(admin):
    def scenarios():
        return client.get("/api/v1/power/region-scenarios", headers=admin).json()["data"]["scenarios"]

    try:
        original = scenarios()[0]
        res = client.post(
            "/api/v1/power/region-scenarios", headers=admin,
            json={"scenario_name": "TST_REGION_A", "copy_from": original["scenario_id"]},
        )
        assert res.status_code == 200, res.text
        a = res.json()["data"]["scenario_id"]
        res = client.post("/api/v1/power/region-scenarios", headers=admin, json={"scenario_name": "TST_REGION_B"})
        assert res.status_code == 200, res.text
        b = res.json()["data"]["scenario_id"]

        by_id = {s["scenario_id"]: s for s in scenarios()}
        assert original["is_default"] is True
        assert by_id[a]["is_default"] is False
        protected = client.delete(f"/api/v1/power/region-scenarios/{original['scenario_id']}", headers=admin)
        assert protected.status_code == 400, protected.text
        assert protected.json()["error_code"] == "SCENARIO_DEFAULT"
        assert len(by_id[a]["regions"]) == len(original["regions"])
        assert by_id[b]["regions"] == []

        codes = []
        for name in ("TST_ONE", "TST_TWO"):
            res = client.post("/api/v1/power/regions", headers=admin, json={"region_name": name, "scenario_id": b})
            assert res.status_code == 200, res.text
            codes.append(res.json()["data"]["region_code"])

        res = client.post("/api/v1/power/counties", headers=admin, json={"county_name": "TST_COUNTY"})
        assert res.status_code == 200, res.text
        county_id = res.json()["data"]["county_id"]
        by_id = {s["scenario_id"]: s for s in scenarios()}
        assert any(c["county_id"] == county_id for c in by_id[a]["unassigned"])
        assert any(c["county_id"] == county_id for c in by_id[b]["unassigned"])
        res = client.patch(
            f"/api/v1/power/counties/{county_id}", headers=admin,
            json={"scenario_id": b, "region_code": codes[0]},
        )
        assert res.status_code == 200, res.text

        mismatch = client.patch(
            f"/api/v1/power/counties/{county_id}", headers=admin,
            json={"scenario_id": a, "region_code": codes[1]},
        )
        assert mismatch.status_code == 400

        res = client.patch(
            f"/api/v1/power/counties/{county_id}", headers=admin,
            json={"scenario_id": b, "region_code": codes[1]},
        )
        assert res.status_code == 200, res.text

        res = client.post(
            "/api/v1/power/management", headers=admin,
            json={"management_code": "TST_REGION", "management_name": "TST_REGION", ,
                  "county": "宜蘭縣", "grid_county": "TST_COUNTY", "grid_county_reason": "引接需要"},
        )
        assert res.status_code == 200, res.text
        assert client.delete(f"/api/v1/power/counties/{county_id}", headers=admin).status_code == 400
        assert client.delete(f"/api/v1/power/regions/{codes[1]}", headers=admin).status_code == 400

        res = client.patch(f"/api/v1/power/region-scenarios/{b}", headers=admin, json={"scenario_name": "TST_REGION_C"})
        assert res.status_code == 200, res.text
        assert client.delete(f"/api/v1/power/region-scenarios/{b}", headers=admin).status_code == 200
    finally:
        db_manager.execute("DELETE FROM management WHERE management_code LIKE 'TST_REGION%'")
        db_manager.execute("DELETE FROM county WHERE county_name = 'TST_COUNTY'")
        for table in ("scenario_county", "region", "region_scenario"):
            db_manager.execute(
                f"DELETE FROM {table} WHERE scenario_id IN "
                "(SELECT scenario_id FROM region_scenario WHERE scenario_name LIKE 'TST_REGION%')"
            )
