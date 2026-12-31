"""電廠主檔改成管理單位，並刪除管理單位生效期間。"""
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
    """
    CREATE VIEW assistant_management AS
    SELECT m.management_id, m.management_code, m.management_name, m.ownership, m.management_kind,
           m.county, m.grid_county, m.grid_county_reason, m.grid_connection
    FROM management m
    """,
    """
    CREATE VIEW assistant_management_region AS
    SELECT m.management_id, m.management_code, m.management_name,
           s.scenario_id, s.scenario_name,
           m.county, sr.region_name AS site_region,
           m.grid_county, gr.region_name AS grid_region
    FROM management m
    CROSS JOIN region_scenario s
    LEFT JOIN county c ON c.county_name = m.county
    LEFT JOIN scenario_county sc ON sc.scenario_id = s.scenario_id AND sc.county_id = c.county_id
    LEFT JOIN region sr ON sr.region_code = sc.region_code
    LEFT JOIN county gc ON gc.county_name = m.grid_county
    LEFT JOIN scenario_county gsc ON gsc.scenario_id = s.scenario_id AND gsc.county_id = gc.county_id
    LEFT JOIN region gr ON gr.region_code = gsc.region_code
    """,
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
        SELECT pup.status, pup.primary_fuel_id, pup.secondary_fuel_id
        FROM physical_unit pu
        JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
        WHERE pu.unit_id = u.unit_id
          AND {COVERS_TODAY}
        ORDER BY CASE pup.status WHEN 'commercial' THEN 0 ELSE 1 END,
                 pu.sort_order, pu.physical_unit_id
        LIMIT 1
    ) snap ON true
    LEFT JOIN fuel pf ON pf.fuel_id = snap.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = snap.secondary_fuel_id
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
    LEFT JOIN fuel pf ON pf.fuel_id = pup.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = pup.secondary_fuel_id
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
    JOIN fuel pf ON pf.fuel_id = pup.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = pup.secondary_fuel_id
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
            "assistant_plant_period",
            "assistant_plant_region",
            "assistant_plant",
            "assistant_unit",
            "assistant_unit_region",
            "assistant_physical_unit",
            "assistant_physical_unit_period",
            "assistant_outage_block",
        ):
            tx.execute(f"DROP VIEW IF EXISTS {name}")

        tx.execute("DROP TABLE IF EXISTS plant_period")

        tx.execute("ALTER TABLE plant RENAME TO management")
        tx.execute("ALTER TABLE management RENAME COLUMN plant_id TO management_id")
        tx.execute("ALTER TABLE management RENAME COLUMN plant_code TO management_code")
        tx.execute("ALTER TABLE management RENAME COLUMN plant_name TO management_name")
        tx.execute("ALTER TABLE management RENAME COLUMN site_kind TO management_kind")
        tx.execute("ALTER TABLE unit RENAME COLUMN plant_id TO management_id")

        tx.execute("ALTER TABLE management DROP CONSTRAINT IF EXISTS plant_site_kind_check")
        tx.execute("ALTER TABLE management DROP CONSTRAINT IF EXISTS plant_ownership_site_check")
        tx.execute("ALTER TABLE management DROP CONSTRAINT IF EXISTS plant_ownership_check")
        tx.execute("DROP INDEX IF EXISTS ux_plant_one_purchase")

        tx.execute("ALTER INDEX IF EXISTS plant_pkey RENAME TO management_pkey")
        tx.execute("ALTER INDEX IF EXISTS plant_plant_code_key RENAME TO management_management_code_key")
        tx.execute("ALTER INDEX IF EXISTS ix_plant_code_trgm RENAME TO ix_management_code_trgm")
        tx.execute("ALTER INDEX IF EXISTS ix_plant_name_trgm RENAME TO ix_management_name_trgm")
        tx.execute("ALTER INDEX IF EXISTS ix_unit_plant RENAME TO ix_unit_management")

        tx.execute("ALTER TABLE management RENAME CONSTRAINT plant_county_fk TO management_county_fk")
        tx.execute("ALTER TABLE management RENAME CONSTRAINT plant_grid_county_fkey TO management_grid_county_fkey")
        tx.execute("ALTER TABLE management RENAME CONSTRAINT plant_grid_connection_check TO management_grid_connection_check")
        tx.execute("ALTER TABLE management RENAME CONSTRAINT plant_grid_county_check TO management_grid_county_check")
        tx.execute("ALTER TABLE unit RENAME CONSTRAINT unit_plant_id_fkey TO unit_management_id_fkey")

        tx.execute(
            """
            UPDATE management
            SET management_kind = 'office',
                ownership = 'own',
                updated_at = now()
            WHERE management_code IN ('DRE', 'DPS')
            """
        )
        tx.execute(
            """
            UPDATE management
            SET management_kind = 'purchase',
                ownership = 'ipp',
                updated_at = now()
            WHERE management_code = 'PURCHASE'
            """
        )
        tx.execute(
            """
            ALTER TABLE management
            ADD CONSTRAINT management_kind_check
            CHECK (management_kind IN ('plant', 'office', 'purchase'))
            """
        )
        tx.execute(
            """
            ALTER TABLE management
            ADD CONSTRAINT management_ownership_kind_check
            CHECK (
                (management_kind = 'plant' AND ownership IN ('own', 'ipp'))
                OR (management_kind = 'office' AND ownership = 'own')
                OR (management_kind = 'purchase' AND ownership = 'ipp')
            )
            """
        )
        tx.execute(
            """
            CREATE UNIQUE INDEX ux_management_one_purchase
            ON management (management_kind)
            WHERE management_kind = 'purchase'
            """
        )
        tx.execute(
            "CREATE INDEX IF NOT EXISTS ix_management_kind ON management (management_kind)"
        )
        tx.execute(
            """
            UPDATE menu
            SET menu_name = '管理單位與機組'
            WHERE menu_key = 'power-units'
            """
        )

        for sql in VIEWS:
            tx.execute(sql)
    print("management unit ready")


if __name__ == "__main__":
    main()
