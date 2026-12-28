"""虛擬機組直接保存縣市，未填的縣市由所屬電廠帶入。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute("SELECT pg_advisory_xact_lock(42043)")
        tx.execute("LOCK TABLE plant, unit IN ACCESS EXCLUSIVE MODE")
        tx.execute(
            """
            UPDATE unit u SET
                county = p.county,
                grid_county = CASE WHEN p.county IS NULL THEN NULL ELSE COALESCE(p.grid_county, p.county) END,
                grid_county_reason = p.grid_county_reason
            FROM plant p
            WHERE p.plant_id = u.plant_id
              AND (NOT u.location_override OR u.county IS NULL)
            """
        )
        view = tx.query(
            """
            SELECT pg_get_userbyid(c.relowner) AS owner, c.reloptions
            FROM pg_class c WHERE c.oid = CAST('assistant_unit_region' AS regclass)
            """
        )[0]
        tx.execute("DROP VIEW assistant_unit_region")
        tx.execute("ALTER TABLE unit DROP COLUMN location_override")
        options = " WITH (" + ", ".join(view["reloptions"]) + ")" if view["reloptions"] else ""
        tx.execute(
            f"""
            CREATE VIEW assistant_unit_region{options} AS
            SELECT u.unit_id, u.unit_code, u.unit_name, p.plant_id, p.plant_name,
                   s.scenario_id, s.scenario_name,
                   u.county, sr.region_name AS site_region,
                   u.grid_county, gr.region_name AS grid_region,
                   u.grid_county_reason
            FROM unit u
            JOIN plant p ON p.plant_id = u.plant_id
            CROSS JOIN region_scenario s
            LEFT JOIN county c ON c.county_name = u.county
            LEFT JOIN scenario_county sc ON sc.scenario_id = s.scenario_id AND sc.county_id = c.county_id
            LEFT JOIN region sr ON sr.region_code = sc.region_code
            LEFT JOIN county gc ON gc.county_name = u.grid_county
            LEFT JOIN scenario_county gsc ON gsc.scenario_id = s.scenario_id AND gsc.county_id = gc.county_id
            LEFT JOIN region gr ON gr.region_code = gsc.region_code
            """
        )
        owner = '"' + view["owner"].replace('"', '""') + '"'
        tx.execute(f"ALTER VIEW assistant_unit_region OWNER TO {owner}")
    print("virtual unit counties stored")


if __name__ == "__main__":
    main()
