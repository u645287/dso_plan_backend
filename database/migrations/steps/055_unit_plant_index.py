"""加速依電廠查詢與統計機組。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute("CREATE INDEX IF NOT EXISTS ix_unit_plant ON unit (plant_id, sort_order, unit_code)")


if __name__ == "__main__":
    main()
