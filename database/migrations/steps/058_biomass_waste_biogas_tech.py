"""移除未使用的 Other，改新增生質能、廢棄物、沼氣技術類別。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

NEW_TYPES = (
    ("BIOMASS", "生質能", 110),
    ("WASTE", "廢棄物", 120),
    ("BIOGAS", "垃圾、沼氣", 130),
)


def main() -> None:
    with db_manager.transaction() as tx:
        for code, name, sort_order in NEW_TYPES:
            exists = tx.query(
                "SELECT 1 FROM unit_tech_type WHERE type_code = :code",
                {"code": code},
            )
            if exists:
                continue
            tx.execute(
                """
                INSERT INTO unit_tech_type (type_code, type_name, sort_order)
                VALUES (:code, :name, :sort_order)
                """,
                {"code": code, "name": name, "sort_order": sort_order},
            )
        used = tx.query(
            """
            SELECT 1
            FROM unit_tech_type t
            WHERE t.type_code = 'Other'
              AND (
                EXISTS (SELECT 1 FROM unit u WHERE u.tech_type_id = t.tech_type_id)
                OR EXISTS (SELECT 1 FROM physical_unit p WHERE p.tech_type_id = t.tech_type_id)
              )
            LIMIT 1
            """
        )
        if used:
            raise RuntimeError("技術類別 Other 仍被機組使用，無法移除")
        tx.execute("DELETE FROM unit_tech_type WHERE type_code = 'Other'")
    print("biomass waste biogas tech types ready")


if __name__ == "__main__":
    main()
