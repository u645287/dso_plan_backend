"""燃料改記在虛擬機組；實體機組期間沿用所屬虛擬機組的燃料。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

COVERS_TODAY = """
(
  (pup.effective_from IS NULL OR pup.effective_from <= CURRENT_DATE)
  AND (pup.effective_to IS NULL OR CURRENT_DATE < pup.effective_to)
)
"""

VIEWS = (
    f"""
    CREATE VIEW assistant_unit AS
    SELECT u.unit_id, u.unit_code, u.unit_name, m.management_code, m.management_name,
           u.review_pending, u.review_note,
           tt.type_code AS tech_type_code, tt.type_name AS tech_type_name,
           snap.status,
           pf.fuel_code AS primary_fuel_code, pf.fuel_name AS primary_fuel_name,
           sf.fuel_name AS secondary_fuel_name, pf.outage_exempt,
           (
             SELECT COALESCE(SUM(pup.capacity_mw), 0)
             FROM physical_unit pu
             JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
             WHERE pu.unit_id = u.unit_id
               AND {COVERS_TODAY}
           ) AS capacity_mw,
           u.grid_connection, u.wind_site
    FROM unit u
    JOIN management m ON m.management_id = u.management_id
    LEFT JOIN unit_tech_type tt ON tt.tech_type_id = u.tech_type_id
    LEFT JOIN LATERAL (
        SELECT pup.status
        FROM physical_unit pu
        JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
        WHERE pu.unit_id = u.unit_id
          AND {COVERS_TODAY}
        ORDER BY CASE pup.status WHEN 'commercial' THEN 0 ELSE 1 END,
                 pu.sort_order, pu.physical_unit_id
        LIMIT 1
    ) snap ON true
    LEFT JOIN fuel pf ON pf.fuel_id = u.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = u.secondary_fuel_id
    """,
    """
    CREATE VIEW assistant_unit_region AS
    SELECT u.unit_id, u.unit_code, u.unit_name, m.management_id, m.management_name,
           s.scenario_id, s.scenario_name,
           u.county, sr.region_name AS site_region,
           u.grid_county, gr.region_name AS grid_region, u.grid_county_reason
    FROM unit u
    JOIN management m ON m.management_id = u.management_id
    CROSS JOIN region_scenario s
    LEFT JOIN county c ON c.county_name = u.county
    LEFT JOIN scenario_county sc ON sc.scenario_id = s.scenario_id AND sc.county_id = c.county_id
    LEFT JOIN region sr ON sr.region_code = sc.region_code
    LEFT JOIN county gc ON gc.county_name = u.grid_county
    LEFT JOIN scenario_county gsc ON gsc.scenario_id = s.scenario_id AND gsc.county_id = gc.county_id
    LEFT JOIN region gr ON gr.region_code = gsc.region_code
    """,
    f"""
    CREATE VIEW assistant_physical_unit AS
    SELECT pu.physical_unit_id, pu.physical_code, pu.physical_name,
           u.unit_id, u.unit_code, u.unit_name, m.management_name,
           tt.type_code AS tech_type_code, tt.type_name AS tech_type_name,
           pup.status, pup.capacity_mw, pup.effective_from, pup.effective_to,
           pf.fuel_code AS primary_fuel_code, pf.fuel_name AS primary_fuel_name,
           sf.fuel_name AS secondary_fuel_name, pf.outage_exempt
    FROM physical_unit pu
    JOIN unit u ON u.unit_id = pu.unit_id
    JOIN management m ON m.management_id = u.management_id
    LEFT JOIN unit_tech_type tt ON tt.tech_type_id = pu.tech_type_id
    LEFT JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
      AND {COVERS_TODAY}
    LEFT JOIN fuel pf ON pf.fuel_id = u.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = u.secondary_fuel_id
    """,
    """
    CREATE VIEW assistant_physical_unit_period AS
    SELECT pu.physical_unit_id, pu.physical_code, pu.physical_name,
           u.unit_code, u.unit_name, m.management_name,
           pup.effective_from, pup.effective_to, pup.status, pup.capacity_mw,
           pf.fuel_name AS primary_fuel_name, sf.fuel_name AS secondary_fuel_name,
           pf.outage_exempt
    FROM physical_unit_period pup
    JOIN physical_unit pu ON pu.physical_unit_id = pup.physical_unit_id
    JOIN unit u ON u.unit_id = pu.unit_id
    JOIN management m ON m.management_id = u.management_id
    LEFT JOIN fuel pf ON pf.fuel_id = u.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = u.secondary_fuel_id
    """,
    """
    CREATE VIEW assistant_outage_block AS
    SELECT r.plan_year, f.ref_type, f.name AS ref_name, c.commit_id,
           blk ->> 'block_id' AS block_id,
           NULLIF(blk ->> 'unit_id', '')::bigint AS physical_unit_id,
           pu.physical_code, pu.physical_name, u.unit_code, u.unit_name, m.management_name,
           (blk ->> 'start')::date AS start_date,
           (blk ->> 'end')::date AS end_exclusive,
           NULLIF(blk ->> 'outage_mw', '')::numeric AS outage_mw,
           COALESCE(blk ->> 'note', '') AS note
    FROM outage_repo r
    JOIN outage_ref f ON f.repo_id = r.repo_id
    JOIN outage_commit c ON c.commit_id = f.commit_id
    CROSS JOIN LATERAL jsonb_array_elements(COALESCE(c.snapshot -> 'blocks', '[]'::jsonb)) AS blk
    LEFT JOIN physical_unit pu ON pu.physical_unit_id = NULLIF(blk ->> 'unit_id', '')::bigint
    LEFT JOIN unit u ON u.unit_id = pu.unit_id
    LEFT JOIN management m ON m.management_id = u.management_id
    """,
)


def main() -> None:
    with db_manager.transaction() as tx:
        for name in (
            "assistant_unit",
            "assistant_unit_region",
            "assistant_physical_unit",
            "assistant_physical_unit_period",
            "assistant_outage_block",
        ):
            tx.execute(f"DROP VIEW IF EXISTS {name}")

        tx.execute(
            """
            ALTER TABLE unit
            ADD COLUMN IF NOT EXISTS primary_fuel_id BIGINT REFERENCES fuel(fuel_id),
            ADD COLUMN IF NOT EXISTS secondary_fuel_id BIGINT REFERENCES fuel(fuel_id)
            """
        )
        tx.execute("ALTER TABLE unit DROP CONSTRAINT IF EXISTS ck_unit_secondary_fuel")
        tx.execute(
            """
            ALTER TABLE unit
            ADD CONSTRAINT ck_unit_secondary_fuel
            CHECK (secondary_fuel_id IS NULL OR secondary_fuel_id <> primary_fuel_id)
            """
        )
        tx.execute(
            f"""
            UPDATE unit u
            SET primary_fuel_id = src.primary_fuel_id,
                secondary_fuel_id = src.secondary_fuel_id
            FROM (
                SELECT DISTINCT ON (pu.unit_id)
                       pu.unit_id, pup.primary_fuel_id, pup.secondary_fuel_id
                FROM physical_unit pu
                JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
                ORDER BY pu.unit_id,
                         CASE WHEN {COVERS_TODAY} THEN 0 ELSE 1 END,
                         pu.sort_order, pu.physical_unit_id,
                         pup.effective_from NULLS FIRST
            ) src
            WHERE u.unit_id = src.unit_id
              AND u.primary_fuel_id IS NULL
            """
        )
        tx.execute(
            """
            UPDATE physical_unit_period pup
            SET primary_fuel_id = u.primary_fuel_id,
                secondary_fuel_id = u.secondary_fuel_id
            FROM physical_unit pu
            JOIN unit u ON u.unit_id = pu.unit_id
            WHERE pup.physical_unit_id = pu.physical_unit_id
              AND u.primary_fuel_id IS NOT NULL
            """
        )
        tx.execute("CREATE INDEX IF NOT EXISTS ix_unit_primary_fuel ON unit (primary_fuel_id)")
        for sql in VIEWS:
            tx.execute(sql)
    print("unit fuel ready")


if __name__ == "__main__":
    main()
