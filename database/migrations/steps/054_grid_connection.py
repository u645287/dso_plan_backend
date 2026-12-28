"""電廠與虛擬機組的電網並聯分類。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        for table in ("plant", "unit"):
            tx.execute(
                f"""
                ALTER TABLE {table}
                ADD COLUMN grid_connection VARCHAR(16) NOT NULL DEFAULT 'main'
                CHECK (grid_connection IN ('main', 'isolated'))
                """
            )
        for view, table, key in (
            ("assistant_plant", "plant", "plant_id"),
            ("assistant_unit", "unit", "unit_id"),
        ):
            row = tx.query(
                """
                SELECT pg_get_viewdef(c.oid, true) AS definition, c.reloptions
                FROM pg_class c WHERE c.oid = CAST(:name AS regclass)
                """,
                {"name": view},
            )[0]
            definition = row["definition"].strip().rstrip(";")
            options = " WITH (" + ", ".join(row["reloptions"]) + ")" if row["reloptions"] else ""
            tx.execute(
                f"""
                CREATE OR REPLACE VIEW {view}{options} AS
                SELECT v.*, source.grid_connection
                FROM ({definition}) v
                JOIN {table} source ON source.{key} = v.{key}
                """
            )
    print("grid connection ready")


if __name__ == "__main__":
    main()
