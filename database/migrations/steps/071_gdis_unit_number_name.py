"""GDIS 對照號碼與名稱改為 gdis_unit_number、gdis_unit_name。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def _columns(table: str) -> set[str]:
    return {
        r["column_name"]
        for r in db_manager.query(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = :t
            """,
            {"t": table},
        )
    }


def _rename(table: str, old: str, new: str) -> None:
    cols = _columns(table)
    if old in cols and new not in cols:
        db_manager.execute(f"ALTER TABLE {table} RENAME COLUMN {old} TO {new}")


def _rewrite_links(column: str) -> None:
    db_manager.execute(
        f"""
        UPDATE gdis_sync_item
        SET {column} = jsonb_set(
            {column},
            '{{links}}',
            (
                SELECT COALESCE(
                    jsonb_agg(
                        (link - 'unit_number' - 'unit_name')
                        || jsonb_build_object(
                            'gdis_unit_number', COALESCE(link->'gdis_unit_number', link->'unit_number'),
                            'gdis_unit_name', COALESCE(link->'gdis_unit_name', link->'unit_name')
                        )
                    ),
                    '[]'::jsonb
                )
                FROM jsonb_array_elements({column}->'links') AS link
            )
        )
        WHERE jsonb_typeof({column}->'links') = 'array'
        """
    )


def main() -> None:
    _rename("gdis_unit_link", "unit_number", "gdis_unit_number")
    _rename("gdis_unit_link", "unit_name", "gdis_unit_name")
    _rename("gdis_sync_item", "unit_number", "gdis_unit_number")
    db_manager.execute("ALTER INDEX IF EXISTS ux_gdis_unit_link_unit_number RENAME TO ux_gdis_unit_link_gdis_unit_number")
    db_manager.execute("ALTER INDEX IF EXISTS ix_gdis_link_number_trgm RENAME TO ix_gdis_link_gdis_unit_number_trgm")
    db_manager.execute("ALTER INDEX IF EXISTS ix_gdis_link_name_trgm RENAME TO ix_gdis_link_gdis_unit_name_trgm")
    db_manager.execute("DROP VIEW IF EXISTS assistant_gdis_link")
    db_manager.execute(
        """
        CREATE VIEW assistant_gdis_link AS
        SELECT l.gdis_unit_id, l.unit_id, u.unit_code, u.unit_name, l.link_role,
               l.gdis_unit_number, l.gdis_unit_name
        FROM gdis_unit_link l
        LEFT JOIN unit u ON u.unit_id = l.unit_id
        """
    )
    _rewrite_links("current_payload")
    _rewrite_links("proposed_payload")
    print("gdis unit number and name ready")


if __name__ == "__main__":
    main()
