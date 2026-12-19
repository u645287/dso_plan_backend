import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS role (
            role_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            role_code     VARCHAR(32) NOT NULL UNIQUE,
            role_name     VARCHAR(64) NOT NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS permission (
            permission_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            permission_name   VARCHAR(64) NOT NULL UNIQUE,
            display_name      VARCHAR(64) NOT NULL
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS role_permission (
            role_id         UUID NOT NULL REFERENCES role(role_id) ON DELETE CASCADE,
            permission_id   UUID NOT NULL REFERENCES permission(permission_id) ON DELETE CASCADE,
            PRIMARY KEY (role_id, permission_id)
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS "user" (
            user_id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            account               VARCHAR(64) NOT NULL UNIQUE,
            user_name             VARCHAR(64) NOT NULL,
            password_hash         TEXT NOT NULL,
            role_id               UUID NOT NULL REFERENCES role(role_id),
            is_active             BOOLEAN NOT NULL DEFAULT true,
            must_change_password  BOOLEAN NOT NULL DEFAULT true,
            failed_login_count    INTEGER NOT NULL DEFAULT 0,
            locked_until          TIMESTAMPTZ,
            created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    print("auth rbac tables ready")


if __name__ == "__main__":
    main()
