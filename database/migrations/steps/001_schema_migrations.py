import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            id          VARCHAR(16) PRIMARY KEY,
            filename    VARCHAR(255) NOT NULL,
            summary     TEXT,
            applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    print("schema_migrations ready")


if __name__ == "__main__":
    main()
