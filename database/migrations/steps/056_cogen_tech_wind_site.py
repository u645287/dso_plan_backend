"""汽電共生改為技術類別，並為風力虛擬機組加上陸域／離岸。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

COGEN_FUELS = ("cogen", "cogen(thermal)", "cogen(renewable)")


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute(
            """
            ALTER TABLE unit
            ADD COLUMN wind_site VARCHAR(16)
            CHECK (wind_site IS NULL OR wind_site IN ('onshore', 'offshore'))
            """
        )
        tx.execute(
            """
            INSERT INTO unit_tech_type (type_code, type_name, sort_order)
            SELECT 'COGEN', '汽電共生', 35
            WHERE NOT EXISTS (
                SELECT 1 FROM unit_tech_type WHERE type_code = 'COGEN'
            )
            """
        )
        used = tx.query(
            """
            SELECT 1
            FROM physical_unit_period pup
            JOIN fuel f ON f.fuel_id IN (pup.primary_fuel_id, pup.secondary_fuel_id)
            WHERE f.fuel_code = ANY(CAST(string_to_array(:codes, ',') AS text[]))
            LIMIT 1
            """,
            {"codes": ",".join(COGEN_FUELS)},
        )
        if used:
            raise RuntimeError("汽電共生燃料仍被機組使用，無法移除")
        tx.execute(
            """
            DELETE FROM fuel
            WHERE fuel_code = ANY(CAST(string_to_array(:codes, ',') AS text[]))
            """,
            {"codes": ",".join(COGEN_FUELS)},
        )
        tx.execute(
            """
            UPDATE unit u
            SET wind_site = CASE
                WHEN u.unit_code = 'OffshorePhase1Wind' OR u.unit_name LIKE '%離岸%'
                    THEN 'offshore'
                ELSE 'onshore'
            END
            FROM unit_tech_type tt
            WHERE tt.tech_type_id = u.tech_type_id
              AND tt.type_code = 'WT'
            """
        )
        row = tx.query(
            """
            SELECT pg_get_viewdef(c.oid, true) AS definition, c.reloptions
            FROM pg_class c WHERE c.oid = CAST('assistant_unit' AS regclass)
            """
        )[0]
        definition = row["definition"].strip().rstrip(";")
        options = " WITH (" + ", ".join(row["reloptions"]) + ")" if row["reloptions"] else ""
        tx.execute(
            f"""
            CREATE OR REPLACE VIEW assistant_unit{options} AS
            SELECT v.*, source.wind_site
            FROM ({definition}) v
            JOIN unit source ON source.unit_id = v.unit_id
            """
        )
    print("cogen tech type and wind site ready")


if __name__ == "__main__":
    main()
