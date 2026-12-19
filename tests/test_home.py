from fastapi.testclient import TestClient

from app import app
from tests.helpers import auth_header, login_ready

client = TestClient(app)


def _home(account: str) -> dict:
    token = login_ready(client, account)
    res = client.get("/api/v1/home", headers=auth_header(token))
    assert res.status_code == 200, res.text
    return res.json()["data"]


def test_home_requires_login():
    assert client.get("/api/v1/home").status_code == 401


def test_data_role_sees_only_data_section():
    data = _home("data01")
    assert data["today"]
    assert data["data"] == {"status": "planning"}
    assert not {"outage", "units", "admin"} & data.keys()


def test_admin_sees_every_section():
    data = _home("admin")
    assert {"data", "outage", "units", "admin"} <= data.keys()
    units = data["units"]
    assert units["unit_count"] == sum(units["status_counts"].values())
    assert units["commercial_mw"] >= 0
    assert data["admin"]["active_users"] >= 1
    assert "active_api_keys" in data["admin"]
    for year in data["outage"]["years"]:
        assert year["commit_count"] >= 1
        assert year["last_commit"]["author_name"]
