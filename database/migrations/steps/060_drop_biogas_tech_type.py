"""移除技術類別垃圾、沼氣；這類機組在 GDIS 仍屬汽電共生。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        used = tx.query(
            """
            SELECT 1
            FROM unit_tech_type t
            WHERE t.type_code = 'BIOGAS'
              AND (
                EXISTS (SELECT 1 FROM unit u WHERE u.tech_type_id = t.tech_type_id)
                OR EXISTS (SELECT 1 FROM physical_unit p WHERE p.tech_type_id = t.tech_type_id)
              )
            LIMIT 1
            """
        )
        if used:
            raise RuntimeError("技術類別垃圾、沼氣仍被機組使用，無法移除")
        tx.execute("DELETE FROM unit_tech_type WHERE type_code = 'BIOGAS'")
    print("biogas tech type removed")


if __name__ == "__main__":
    main()
