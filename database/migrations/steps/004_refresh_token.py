import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS refresh_token (
            jti          UUID PRIMARY KEY,
            user_id      BIGINT NOT NULL REFERENCES "user"(user_id) ON DELETE CASCADE,
            token_hash   VARCHAR(64) NOT NULL,
            expires_at   TIMESTAMPTZ NOT NULL,
            revoked_at   TIMESTAMPTZ,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        "CREATE INDEX IF NOT EXISTS idx_refresh_token_user ON refresh_token (user_id)"
    )
    print("refresh_token ready")


if __name__ == "__main__":
    main()
