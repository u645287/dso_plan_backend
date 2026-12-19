from fastapi.testclient import TestClient

from app import app
from tests.helpers import auth_header, login_ready

client = TestClient(app)


def _menu_keys(nodes: list[dict]) -> set[str]:
    keys: set[str] = set()
    for node in nodes:
        keys.add(node["menu_key"])
        keys.update(_menu_keys(node.get("children") or []))
    return keys


def test_data_role_cannot_see_power():
    token = login_ready(client, "data01")
    ok_data = client.get("/api/v1/data/home", headers=auth_header(token))
    assert ok_data.status_code == 200
    denied = client.get("/api/v1/power/home", headers=auth_header(token))
    assert denied.status_code == 403
    menu = client.get("/api/v1/menu", headers=auth_header(token)).json()["data"]
    keys = _menu_keys(menu)
    assert "data-home" in keys
    assert not keys & {"power", "power-home", "power-outage-group", "power-outage", "power-outage-history", "power-units"}
    assert "system" not in keys
    assert "admin-users" not in keys
    assert "admin-keys" not in keys


def test_power_role_cannot_see_data():
    token = login_ready(client, "power01")
    ok_power = client.get("/api/v1/power/home", headers=auth_header(token))
    assert ok_power.status_code == 200
    denied = client.get("/api/v1/data/home", headers=auth_header(token))
    assert denied.status_code == 403


def test_admin_sees_both_and_users():
    token = login_ready(client, "admin")
    assert client.get("/api/v1/data/home", headers=auth_header(token)).status_code == 200
    assert client.get("/api/v1/power/home", headers=auth_header(token)).status_code == 200
    users = client.get("/api/v1/admin/users", headers=auth_header(token))
    assert users.status_code == 200
    assert any(u["account"] == "admin" for u in users.json()["data"])
    menu = client.get("/api/v1/menu", headers=auth_header(token)).json()["data"]
    keys = _menu_keys(menu)
    assert {"data-home", "power", "system", "admin-users", "admin-keys"} <= keys
    assert "power-home" not in keys
    power = next(row for row in menu if row["menu_key"] == "power")
    assert power["path"] in (None, "")
    assert [(c["menu_key"], c["menu_name"]) for c in power["children"]] == [
        ("power-outage-group", "大修排程"),
        ("power-units", "電廠機組管理"),
    ]
    outage = power["children"][0]
    assert outage["path"] is None
    assert [(c["menu_key"], c["menu_name"], c["path"]) for c in outage["children"]] == [
        ("power-outage", "排程作業", "/power/outage"),
        ("power-outage-history", "版本管控", "/power/outage/history"),
    ]
    system = next(row for row in menu if row["menu_key"] == "system")
    assert system["menu_name"] == "系統管理"
    assert system["path"] in (None, "")
    assert [child["menu_key"] for child in system["children"]] == ["admin-users", "admin-keys"]
