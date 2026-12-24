from fastapi.testclient import TestClient

from app import app
from tests.helpers import auth_header, login_ready

client = TestClient(app)


def test_gdis_import_routes_removed():
    admin = auth_header(login_ready(client, "admin"))
    preview = client.post("/api/v1/power/gdis/preview", headers=admin)
    commit = client.post("/api/v1/power/gdis/commit", headers=admin, json={"batch_id": 1})
    assert preview.status_code == 404
    assert commit.status_code == 404


def test_unregistered_status_does_not_query_until_refresh():
    admin = auth_header(login_ready(client, "admin"))
    status = client.get("/api/v1/power/gdis/unregistered", headers=admin)
    assert status.status_code == 200
    data = status.json()["data"]
    assert data["connected"] is False
    assert data["items"] == []
    if not data["configured"]:
        assert data["reason"] == "GDIS_NOT_CONFIGURED"
    refresh = client.post("/api/v1/power/gdis/unregistered/refresh", headers=admin)
    assert refresh.status_code in (200, 500)
    body = refresh.json()
    if refresh.status_code == 200:
        payload = body["data"]
        assert payload["items"] == [] or payload.get("connected") is True
        if not payload.get("configured"):
            assert payload["reason"] == "GDIS_NOT_CONFIGURED"
            assert payload["connected"] is False
        elif not payload.get("connected"):
            assert payload["reason"] in {"GDIS_UNREACHABLE", "GDIS_NOT_CONFIGURED"}
