"""unit_meter 電號欄位改名為 elec_id。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    cols = {
        r["column_name"]
        for r in db_manager.query(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'unit_meter'
            """
        )
    }
    if "electricity_no" in cols and "elec_id" not in cols:
        db_manager.execute("ALTER TABLE unit_meter RENAME COLUMN electricity_no TO elec_id")
    print("unit_meter elec_id ready")


if __name__ == "__main__":
    main()
