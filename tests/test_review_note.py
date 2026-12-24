from fastapi.testclient import TestClient

from app import app
from database.manager import db_manager
from tests.helpers import auth_header, login_ready

client = TestClient(app)


def _cleanup() -> None:
    db_manager.execute("DELETE FROM unit WHERE unit_code LIKE 'TST_%'")
    db_manager.execute("DELETE FROM plant WHERE plant_code LIKE 'TST_%'")


def test_pending_unit_keeps_review_note_and_clears_when_confirmed():
    _cleanup()
    admin = auth_header(login_ready(client, "admin"))
    fuels = {f["fuel_code"]: f for f in client.get("/api/v1/power/fuels", headers=admin).json()["data"]}
    plant = client.post(
        "/api/v1/power/plants",
        headers=admin,
        json={
            "plant_code": "TST_RN",
            "plant_name": "待確認測試電廠",
            "periods": [{"effective_from": "2090-01-01"}],
        },
    ).json()["data"]
    created = client.post(
        "/api/v1/power/units",
        headers=admin,
        json={
            "plant_id": plant["plant_id"],
            "unit_code": "TST_RN1",
            "unit_name": "TST_RN1",
            "review_pending": True,
            "review_note": "容量待核對",
            "periods": [
                {
                    "effective_from": "2090-01-01",
                    "status": "commercial",
                    "capacity_mw": 10,
                    "primary_fuel_id": fuels["gas"]["fuel_id"],
                }
            ],
        },
    )
    assert created.status_code == 200, created.text
    unit = created.json()["data"]
    assert unit["review_pending"] is True
    assert unit["review_note"] == "容量待核對"

    cleared = client.patch(
        f"/api/v1/power/units/{unit['unit_id']}",
        headers=admin,
        json={
            "plant_id": plant["plant_id"],
            "unit_code": "TST_RN1",
            "unit_name": "TST_RN1",
            "review_pending": False,
            "review_note": "容量待核對",
            "periods": [
                {
                    "effective_from": "2090-01-01",
                    "status": "commercial",
                    "capacity_mw": 10,
                    "primary_fuel_id": fuels["gas"]["fuel_id"],
                }
            ],
        },
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["data"]["review_pending"] is False
    assert cleared.json()["data"]["review_note"] in (None, "")
    _cleanup()


def test_live_pending_units_have_review_notes():
    admin = auth_header(login_ready(client, "admin"))
    units = client.get("/api/v1/power/units", headers=admin).json()["data"]
    pending = [u for u in units if u["review_pending"]]
    assert pending
    missing = [u["unit_name"] for u in pending if not (u.get("review_note") or "").strip()]
    assert missing == []
    cc = next((u for u in units if u["unit_name"] == "台中CC#1"), None)
    assert cc is not None
    if cc["review_pending"]:
        assert cc["review_note"]
