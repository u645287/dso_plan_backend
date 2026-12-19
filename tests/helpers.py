from fastapi.testclient import TestClient

from database.manager import db_manager
from security import hash_password

SEED_PASSWORD = "Admin@ChangeMe1"
READY_PASSWORD = "ReadyPassw0rd"


def reset_user(account: str, password: str = SEED_PASSWORD, *, must_change: bool = True) -> None:
    db_manager.execute(
        """
        UPDATE "user"
        SET password_hash = :pwd,
            must_change_password = :must_change,
            failed_login_count = 0,
            locked_until = NULL,
            is_active = true,
            updated_at = now()
        WHERE account = :account
        """,
        {
            "pwd": hash_password(password),
            "must_change": must_change,
            "account": account,
        },
    )


def login(client: TestClient, account: str, password: str):
    return client.post("/api/v1/auth/login", json={"account": account, "password": password})


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def login_ready(client: TestClient, account: str) -> str:
    reset_user(account, READY_PASSWORD, must_change=False)
    res = login(client, account, READY_PASSWORD)
    assert res.status_code == 200, res.text
    return res.json()["data"]["access_token"]
