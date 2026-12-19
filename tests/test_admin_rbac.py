from fastapi.testclient import TestClient

from app import app
from database.manager import db_manager
from tests.helpers import auth_header, login_ready

client = TestClient(app)


def _cleanup() -> None:
    db_manager.execute('DELETE FROM "user" WHERE account = :account', {"account": "review01"})
    db_manager.execute("DELETE FROM role WHERE role_code = :role_code", {"role_code": "reviewer"})
    db_manager.execute(
        "DELETE FROM permission WHERE permission_name = :permission_name",
        {"permission_name": "plan.review"},
    )


def test_data_role_cannot_manage_rbac():
    token = login_ready(client, "data01")
    assert client.get("/api/v1/admin/roles", headers=auth_header(token)).status_code == 403
    assert client.get("/api/v1/admin/permissions", headers=auth_header(token)).status_code == 403


def test_admin_role_permission_crud():
    _cleanup()
    token = login_ready(client, "admin")
    headers = auth_header(token)
    created_perm = client.post(
        "/api/v1/admin/permissions",
        headers=headers,
        json={
            "permission_name": "plan.review",
            "display_name": "計劃覆核",
            "description": "測試用權限",
        },
    )
    assert created_perm.status_code == 200, created_perm.text
    permission_id = created_perm.json()["data"]["permission_id"]

    created_role = client.post(
        "/api/v1/admin/roles",
        headers=headers,
        json={"role_code": "reviewer", "role_name": "覆核", "description": "測試角色"},
    )
    assert created_role.status_code == 200, created_role.text
    role_id = created_role.json()["data"]["role_id"]

    assigned = client.put(
        f"/api/v1/admin/roles/{role_id}/permissions",
        headers=headers,
        json={"permissions": ["plan.review", "data.view"]},
    )
    assert assigned.status_code == 200, assigned.text
    assert set(assigned.json()["data"]["permissions"]) == {"plan.review", "data.view"}

    renamed = client.patch(
        f"/api/v1/admin/roles/{role_id}",
        headers=headers,
        json={"role_name": "計劃覆核"},
    )
    assert renamed.status_code == 200, renamed.text

    created_user = client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "account": "review01",
            "user_name": "覆核測試",
            "password": "ReadyPassw0rd",
            "role_code": "reviewer",
        },
    )
    assert created_user.status_code == 200, created_user.text
    user_id = created_user.json()["data"]["user_id"]

    blocked = client.delete(f"/api/v1/admin/roles/{role_id}", headers=headers)
    assert blocked.status_code == 400

    deleted_user = client.delete(f"/api/v1/admin/users/{user_id}", headers=headers)
    assert deleted_user.status_code == 200, deleted_user.text
    deleted_role = client.delete(f"/api/v1/admin/roles/{role_id}", headers=headers)
    assert deleted_role.status_code == 200, deleted_role.text
    deleted_perm = client.delete(f"/api/v1/admin/permissions/{permission_id}", headers=headers)
    assert deleted_perm.status_code == 200, deleted_perm.text
    _cleanup()
