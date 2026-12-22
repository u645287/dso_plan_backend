import pytest
from fastapi.testclient import TestClient

from app import app
from database.manager import db_manager
from tests.helpers import auth_header, login_ready

client = TestClient(app)
GID_GT = 9900741
GID_ST = 9900746
GID_BODY = 9900551
GID_GREEN = 9900856
NUM_GT = "TST741"
NUM_ST = "TST746"
NUM_BODY = "TST551"
NUM_GREEN = "TST856"


def _cleanup() -> None:
    db_manager.execute(
        """
        DELETE FROM gdis_unit_link
        WHERE unit_number LIKE 'TST%'
           OR gdis_unit_id IN (9900741, 9900746, 9900551, 9900856)
        """
    )
    db_manager.execute("DELETE FROM unit WHERE unit_code LIKE 'TST_%'")
    db_manager.execute("DELETE FROM plant WHERE plant_code LIKE 'TST_%'")


def _unit_payload(plant_id: int, fuel_id: int, code: str, name: str) -> dict:
    return {
        "plant_id": plant_id,
        "unit_code": code,
        "unit_name": name,
        "periods": [
            {
                "effective_from": "2090-01-01",
                "status": "commercial",
                "capacity_mw": 100,
                "primary_fuel_id": fuel_id,
            }
        ],
    }


@pytest.fixture(scope="module")
def env():
    _cleanup()
    admin = auth_header(login_ready(client, "admin"))
    fuels = {f["fuel_code"]: f for f in client.get("/api/v1/power/fuels", headers=admin).json()["data"]}
    plant = client.post(
        "/api/v1/power/plants",
        headers=admin,
        json={
            "plant_code": "TST_GL",
            "plant_name": "對照測試電廠",
            "ownership": "own",
            "periods": [{"effective_from": "2090-01-01"}],
        },
    ).json()["data"]
    cc = client.post(
        "/api/v1/power/units",
        headers=admin,
        json=_unit_payload(plant["plant_id"], fuels["gas"]["fuel_id"], "TST_CC", "TST_CC"),
    ).json()["data"]
    body = client.post(
        "/api/v1/power/units",
        headers=admin,
        json=_unit_payload(plant["plant_id"], fuels["gas"]["fuel_id"], "TST_BD", "TST_BD"),
    ).json()["data"]
    yield {"admin": admin, "cc": cc, "body": body}
    _cleanup()


def test_live_cc_returns_two_links_and_st_number_maps_back():
    admin = auth_header(login_ready(client, "admin"))
    units = client.get("/api/v1/power/units", headers=admin).json()["data"]
    cc = next((u for u in units if u["unit_name"] == "台中CC#1"), None)
    assert cc is not None
    numbers = {link["unit_number"] for link in cc["gdis_links"]}
    assert numbers >= {"741", "746"}
    assert len(cc["gdis_links"]) >= 2
    found = [u for u in units if any(link["unit_number"] == "746" for link in u.get("gdis_links") or [])]
    assert len(found) == 1
    assert found[0]["unit_id"] == cc["unit_id"]
    assert found[0]["unit_code"] == "741"


def test_cc_unit_returns_two_links(env):
    admin = env["admin"]
    unit_id = env["cc"]["unit_id"]
    for gid, number, name in ((GID_GT, NUM_GT, "TST GT"), (GID_ST, NUM_ST, "TST ST")):
        res = client.post(
            f"/api/v1/power/units/{unit_id}/gdis-links",
            headers=admin,
            json={"gdis_unit_id": gid, "unit_number": number, "link_role": "C", "unit_name": name},
        )
        assert res.status_code == 200, res.text
    listed = client.get("/api/v1/power/units", headers=admin).json()["data"]
    unit = next(u for u in listed if u["unit_id"] == unit_id)
    assert {link["unit_number"] for link in unit["gdis_links"]} == {NUM_GT, NUM_ST}
    found = [u for u in listed if any(link["unit_number"] == NUM_ST for link in u.get("gdis_links") or [])]
    assert len(found) == 1
    assert found[0]["unit_id"] == unit_id


def test_duplicate_unit_number_rejected(env):
    admin = env["admin"]
    unit_id = env["cc"]["unit_id"]
    existing = client.get("/api/v1/power/units", headers=admin).json()["data"]
    cc = next(u for u in existing if u["unit_id"] == unit_id)
    if not any(link["unit_number"] == NUM_ST for link in cc.get("gdis_links") or []):
        created = client.post(
            f"/api/v1/power/units/{unit_id}/gdis-links",
            headers=admin,
            json={"gdis_unit_id": GID_ST, "unit_number": NUM_ST, "link_role": "C", "unit_name": "TST ST"},
        )
        assert created.status_code == 200, created.text
    res = client.post(
        f"/api/v1/power/units/{env['body']['unit_id']}/gdis-links",
        headers=admin,
        json={"gdis_unit_id": GID_BODY, "unit_number": NUM_ST, "link_role": "B", "unit_name": "dup"},
    )
    assert res.status_code == 400
    assert res.json()["error_code"] == "UNIT_NUMBER_EXISTS"


def test_cannot_delete_last_body_link(env):
    admin = env["admin"]
    unit_id = env["body"]["unit_id"]
    created = client.post(
        f"/api/v1/power/units/{unit_id}/gdis-links",
        headers=admin,
        json={"gdis_unit_id": GID_BODY, "unit_number": NUM_BODY, "link_role": "B", "unit_name": "TST body"},
    )
    assert created.status_code == 200, created.text
    green = client.post(
        f"/api/v1/power/units/{unit_id}/gdis-links",
        headers=admin,
        json={"gdis_unit_id": GID_GREEN, "unit_number": NUM_GREEN, "link_role": "K", "unit_name": "TST green"},
    )
    assert green.status_code == 200, green.text
    deleted_green = client.delete(f"/api/v1/power/gdis-links/{GID_GREEN}", headers=admin)
    assert deleted_green.status_code == 200, deleted_green.text
    refused = client.delete(f"/api/v1/power/gdis-links/{GID_BODY}", headers=admin)
    assert refused.status_code == 400
    assert refused.json()["error_code"] == "GDIS_LINK_LAST_BODY"
