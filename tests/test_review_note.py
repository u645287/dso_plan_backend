from fastapi.testclient import TestClient

from app import app
from database.manager import db_manager
from tests.helpers import auth_header, login_ready

client = TestClient(app)


def _cleanup() -> None:
    db_manager.execute("DELETE FROM unit WHERE unit_code LIKE 'TST_%'")
    db_manager.execute("DELETE FROM management WHERE management_code LIKE 'TST_%'")


def test_pending_unit_keeps_review_note_and_clears_when_confirmed():
    _cleanup()
    admin = auth_header(login_ready(client, "admin"))
    plant = client.post(
        "/api/v1/power/management",
        headers=admin,
        json={
            "management_code": "TST_RN",
            "management_name": "待確認測試電廠",
        },
    ).json()["data"]
    created = client.post(
        "/api/v1/power/units",
        headers=admin,
        json={
            "management_id": plant["management_id"],
            "unit_code": "TST_RN1",
            "unit_name": "TST_RN1",
            "review_pending": True,
            "review_note": "容量待核對",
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
            "management_id": plant["management_id"],
            "unit_code": "TST_RN1",
            "unit_name": "TST_RN1",
            "review_pending": False,
            "review_note": "容量待核對",
        },
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["data"]["review_pending"] is False
    assert cleared.json()["data"]["review_note"] in (None, "")
    _cleanup()


def test_live_pending_units_have_review_notes():
    admin = auth_header(login_ready(client, "admin"))
    pending = []
    page = 1
    while True:
        data = client.get("/api/v1/power/pages/units", headers=admin, params={"pending_only": True, "page": page, "page_size": 100}).json()["data"]
        pending.extend(data["items"])
        if page * data["page_size"] >= data["total"] or not data["items"]:
            break
        page += 1
    assert pending
    missing = [u["unit_name"] for u in pending if not (u.get("review_note") or "").strip()]
    assert missing == []
    found = client.get("/api/v1/power/pages/units", headers=admin, params={"q": "台中CC#1", "page_size": 20}).json()["data"]["items"]
    cc = next((u for u in found if u["unit_name"] == "台中CC#1"), None)
    assert cc is not None
    if cc["review_pending"]:
        assert cc["review_note"]
