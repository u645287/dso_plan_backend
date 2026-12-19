import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_logs (
            audit_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            actor        VARCHAR(128) NOT NULL,
            action       VARCHAR(64) NOT NULL,
            target       VARCHAR(128),
            detail       JSONB,
            ip           VARCHAR(64),
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs (created_at DESC)"
    )
    print("audit_logs ready")


if __name__ == "__main__":
    main()
