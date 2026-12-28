"""將國發會區域設為不可刪除的預設情境。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute("SELECT pg_advisory_xact_lock(42043)")
        tx.execute("ALTER TABLE region_scenario ADD COLUMN is_default BOOLEAN NOT NULL DEFAULT FALSE")
        rows = tx.query("SELECT scenario_id FROM region_scenario WHERE scenario_name = '國發會區域'")
        if not rows:
            # 若預設情境已改名，使用建立時的第一個情境。
            rows = tx.query("SELECT scenario_id FROM region_scenario WHERE scenario_id = 1")
        if not rows:
            raise RuntimeError("找不到國發會區域情境")
        tx.execute(
            "UPDATE region_scenario SET is_default = TRUE WHERE scenario_id = :id",
            {"id": rows[0]["scenario_id"]},
        )
        tx.execute(
            "CREATE UNIQUE INDEX ux_region_scenario_default ON region_scenario (is_default) WHERE is_default"
        )
    print("default region scenario ready")


if __name__ == "__main__":
    main()
