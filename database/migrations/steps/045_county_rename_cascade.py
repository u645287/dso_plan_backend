"""縣市改名時同步更新電廠的廠址縣市與引接縣市。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute("ALTER TABLE plant DROP CONSTRAINT plant_county_fk")
        tx.execute(
            "ALTER TABLE plant ADD CONSTRAINT plant_county_fk "
            "FOREIGN KEY (county) REFERENCES county(county_name) ON UPDATE CASCADE"
        )
        tx.execute("ALTER TABLE plant DROP CONSTRAINT plant_grid_county_fkey")
        tx.execute(
            "ALTER TABLE plant ADD CONSTRAINT plant_grid_county_fkey "
            "FOREIGN KEY (grid_county) REFERENCES county(county_name) ON UPDATE CASCADE"
        )
    print("county rename cascade ready")


if __name__ == "__main__":
    main()
