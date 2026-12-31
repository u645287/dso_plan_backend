"""實體機組期間允許容量 0，主燃料可空白。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute("ALTER TABLE physical_unit_period DROP CONSTRAINT IF EXISTS physical_unit_period_capacity_mw_check")
    db_manager.execute(
        """
        ALTER TABLE physical_unit_period
        ADD CONSTRAINT physical_unit_period_capacity_mw_check
        CHECK (capacity_mw >= 0)
        """
    )
    db_manager.execute("ALTER TABLE physical_unit_period ALTER COLUMN primary_fuel_id DROP NOT NULL")
    print("physical unit period allows zero capacity and blank fuel")


if __name__ == "__main__":
    main()
