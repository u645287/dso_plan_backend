import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute("ALTER TABLE unit DROP CONSTRAINT IF EXISTS ck_unit_operating_type")
    db_manager.execute("ALTER TABLE unit DROP COLUMN IF EXISTS operating_type")
    print("unit operating_type dropped")


if __name__ == "__main__":
    main()
