from fastapi.testclient import TestClient

from app import app
from tests.helpers import READY_PASSWORD, SEED_PASSWORD, auth_header, login, reset_user

client = TestClient(app)


def test_login_and_must_change_password_gate():
    reset_user("admin", SEED_PASSWORD, must_change=True)
    res = login(client, "admin", SEED_PASSWORD)
    assert res.status_code == 200
    token = res.json()["data"]["access_token"]
    me = client.get("/api/v1/auth/me", headers=auth_header(token))
    assert me.status_code == 200
    blocked = client.get("/api/v1/menu", headers=auth_header(token))
    assert blocked.status_code == 403
    assert blocked.json()["error_code"] == "MUST_CHANGE_PASSWORD"
    changed = client.post(
        "/api/v1/auth/change-password",
        headers=auth_header(token),
        json={"old_password": SEED_PASSWORD, "new_password": READY_PASSWORD},
    )
    assert changed.status_code == 200
    menu = client.get("/api/v1/menu", headers=auth_header(token))
    assert menu.status_code == 200


def test_lockout_after_failures():
    reset_user("data01", READY_PASSWORD, must_change=False)
    for _ in range(3):
        res = login(client, "data01", "wrong-password")
        assert res.status_code in (401, 423)
    locked = login(client, "data01", READY_PASSWORD)
    assert locked.status_code == 423
    assert locked.json()["error_code"] == "ACCOUNT_LOCKED"
    reset_user("data01", READY_PASSWORD, must_change=False)


def test_web_rejects_api_key():
    reset_user("admin", READY_PASSWORD, must_change=False)
    res = login(client, "admin", READY_PASSWORD)
    token = res.json()["data"]["access_token"]
    denied = client.get(
        "/api/v1/auth/me",
        headers={**auth_header(token), "X-API-KEY": "dso_dummy"},
    )
    assert denied.status_code == 401
    assert denied.json()["error_code"] == "AUTH_METHOD_DENIED"
