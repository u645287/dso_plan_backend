import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS menu (
            menu_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            menu_key        VARCHAR(64) NOT NULL UNIQUE,
            menu_name       VARCHAR(64) NOT NULL,
            path            VARCHAR(128) NOT NULL,
            section_code    VARCHAR(16) NOT NULL,
            permission_name VARCHAR(64),
            sort_order      INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    print("menu ready")


if __name__ == "__main__":
    main()
