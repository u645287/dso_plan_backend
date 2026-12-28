"""縣市改名時，允許電廠與機組同步更新廠址及引接縣市。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        for table, constraint in (
            ("plant", "plant_county_fk"),
            ("plant", "plant_grid_county_fkey"),
            ("unit", "unit_county_fkey"),
            ("unit", "unit_grid_county_fkey"),
        ):
            tx.execute(f"ALTER TABLE {table} ALTER CONSTRAINT {constraint} DEFERRABLE INITIALLY IMMEDIATE")
    print("county rename constraints ready")


if __name__ == "__main__":
    main()
