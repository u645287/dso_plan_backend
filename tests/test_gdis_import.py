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


def test_unregistered_routes_moved_to_gdis_sync():
    admin = auth_header(login_ready(client, "admin"))
    status = client.get("/api/v1/power/gdis/unregistered", headers=admin)
    refresh = client.post("/api/v1/power/gdis/unregistered/refresh", headers=admin)
    draft = client.post("/api/v1/power/gdis/ipp-draft", headers=admin)
    diff = client.post("/api/v1/power/gdis/ipp-sync", headers=admin)
    assert status.status_code == 410
    assert refresh.status_code == 410
    assert draft.status_code == 410
    assert diff.status_code == 410
