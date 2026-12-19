import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS api_key (
            api_key_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            name           VARCHAR(128) NOT NULL,
            key_prefix     VARCHAR(32) NOT NULL,
            key_hash       VARCHAR(64) NOT NULL UNIQUE,
            scopes         JSONB NOT NULL DEFAULT '[]'::jsonb,
            allowed_ips    JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_by     UUID REFERENCES "user"(user_id),
            created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            revoked_at     TIMESTAMPTZ,
            last_used_at   TIMESTAMPTZ,
            effective_from TIMESTAMPTZ,
            effective_to   TIMESTAMPTZ
        )
        """
    )
    print("api_key ready")


if __name__ == "__main__":
    main()
