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
        WHERE gdis_unit_number LIKE 'TST%'
           OR gdis_unit_id IN (9900741, 9900746, 9900551, 9900856)
        """
    )
    db_manager.execute("DELETE FROM unit WHERE unit_code LIKE 'TST_%'")
    db_manager.execute("DELETE FROM management WHERE management_code LIKE 'TST_%'")


def _unit_payload(management_id: int, fuel_id: int, code: str, name: str) -> dict:
    return {
        "management_id": management_id,
        "unit_code": code,
        "unit_name": name,
    }


@pytest.fixture(scope="module")
def env():
    _cleanup()
    admin = auth_header(login_ready(client, "admin"))
    fuels = {f["fuel_code"]: f for f in client.get("/api/v1/power/fuels", headers=admin).json()["data"]}
    plant = client.post(
        "/api/v1/power/management",
        headers=admin,
        json={
            "management_code": "TST_GL",
            "management_name": "對照測試電廠",
            "ownership": "own",
        },
    ).json()["data"]
    cc = client.post(
        "/api/v1/power/units",
        headers=admin,
        json=_unit_payload(plant["management_id"], fuels["gas"]["fuel_id"], "TST_CC", "TST_CC"),
    ).json()["data"]
    body = client.post(
        "/api/v1/power/units",
        headers=admin,
        json=_unit_payload(plant["management_id"], fuels["gas"]["fuel_id"], "TST_BD", "TST_BD"),
    ).json()["data"]
    yield {"admin": admin, "cc": cc, "body": body}
    _cleanup()


def test_live_cc_returns_two_links_and_st_number_maps_back():
    admin = auth_header(login_ready(client, "admin"))
    found_cc = client.get("/api/v1/power/pages/units", headers=admin, params={"q": "台中CC#1", "page_size": 20}).json()["data"]["items"]
    cc = next((u for u in found_cc if u["unit_name"] == "台中CC#1"), None)
    assert cc is not None
    numbers = {link["gdis_unit_number"] for link in cc["gdis_links"]}
    assert numbers >= {"741", "746"}
    assert len(cc["gdis_links"]) >= 2
    by_number = client.get("/api/v1/power/pages/units", headers=admin, params={"q": "746", "page_size": 20}).json()["data"]["items"]
    found = [u for u in by_number if any(link["gdis_unit_number"] == "746" for link in u.get("gdis_links") or [])]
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
            json={"gdis_unit_id": gid, "gdis_unit_number": number, "link_role": "C", "gdis_unit_name": name},
        )
        assert res.status_code == 200, res.text
    unit = client.get(f"/api/v1/power/units/{unit_id}", headers=admin).json()["data"]
    assert {link["gdis_unit_number"] for link in unit["gdis_links"]} == {NUM_GT, NUM_ST}
    listed = client.get("/api/v1/power/pages/units", headers=admin, params={"q": NUM_ST, "page_size": 20}).json()["data"]["items"]
    found = [u for u in listed if any(link["gdis_unit_number"] == NUM_ST for link in u.get("gdis_links") or [])]
    assert len(found) == 1
    assert found[0]["unit_id"] == unit_id


def test_duplicate_gdis_unit_number_rejected(env):
    admin = env["admin"]
    unit_id = env["cc"]["unit_id"]
    cc = client.get(f"/api/v1/power/units/{unit_id}", headers=admin).json()["data"]
    if not any(link["gdis_unit_number"] == NUM_ST for link in cc.get("gdis_links") or []):
        created = client.post(
            f"/api/v1/power/units/{unit_id}/gdis-links",
            headers=admin,
            json={"gdis_unit_id": GID_ST, "gdis_unit_number": NUM_ST, "link_role": "C", "gdis_unit_name": "TST ST"},
        )
        assert created.status_code == 200, created.text
    res = client.post(
        f"/api/v1/power/units/{env['body']['unit_id']}/gdis-links",
        headers=admin,
        json={"gdis_unit_id": GID_BODY, "gdis_unit_number": NUM_ST, "link_role": "B", "gdis_unit_name": "dup"},
    )
    assert res.status_code == 400
    assert res.json()["error_code"] == "UNIT_NUMBER_EXISTS"


def test_can_delete_last_body_link(env):
    admin = env["admin"]
    unit_id = env["body"]["unit_id"]
    created = client.post(
        f"/api/v1/power/units/{unit_id}/gdis-links",
        headers=admin,
        json={"gdis_unit_id": GID_BODY, "gdis_unit_number": NUM_BODY, "link_role": "B", "gdis_unit_name": "TST body"},
    )
    assert created.status_code == 200, created.text
    deleted = client.delete(f"/api/v1/power/gdis-links/{GID_BODY}", headers=admin)
    assert deleted.status_code == 200, deleted.text
