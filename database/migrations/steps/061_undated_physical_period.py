"""實體機組起日可空；空白代表從所屬電廠起日開始。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

PLANT_START = """
(
  SELECT MIN(pp.effective_from)
  FROM plant_period pp
  JOIN unit ux ON ux.plant_id = pp.plant_id
  JOIN physical_unit pux ON pux.unit_id = ux.unit_id
  WHERE pux.physical_unit_id = pup.physical_unit_id
)
"""

COVERS_TODAY = f"""
(
  COALESCE(pup.effective_from, {PLANT_START}) <= CURRENT_DATE
  AND (pup.effective_to IS NULL OR CURRENT_DATE < pup.effective_to)
)
"""


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute("ALTER TABLE physical_unit_period ALTER COLUMN effective_from DROP NOT NULL")
        tx.execute("ALTER TABLE physical_unit_period DROP CONSTRAINT IF EXISTS physical_unit_period_check")
        tx.execute("ALTER TABLE physical_unit_period DROP CONSTRAINT IF EXISTS ck_physical_unit_period_dates")
        tx.execute("DROP INDEX IF EXISTS ux_physical_unit_period_undated")
        tx.execute("DROP TRIGGER IF EXISTS physical_unit_period_exclusive ON physical_unit_period")
        tx.execute("DROP FUNCTION IF EXISTS trg_physical_unit_period_exclusive()")
        tx.execute(
            """
            ALTER TABLE physical_unit_period
            ADD CONSTRAINT ck_physical_unit_period_dates
            CHECK (
              effective_to IS NULL
              OR effective_from IS NULL
              OR effective_to > effective_from
            )
            """
        )
        tx.execute(
            """
            CREATE OR REPLACE VIEW assistant_physical_unit_period AS
            SELECT pu.physical_unit_id, pu.physical_code, pu.physical_name,
                   u.unit_code, u.unit_name, p.plant_name,
                   pup.effective_from, pup.effective_to, pup.status, pup.capacity_mw,
                   pf.fuel_name AS primary_fuel_name, sf.fuel_name AS secondary_fuel_name,
                   pf.outage_exempt
            FROM physical_unit_period pup
            JOIN physical_unit pu ON pu.physical_unit_id = pup.physical_unit_id
            JOIN unit u ON u.unit_id = pu.unit_id
            JOIN plant p ON p.plant_id = u.plant_id
            JOIN fuel pf ON pf.fuel_id = pup.primary_fuel_id
            LEFT JOIN fuel sf ON sf.fuel_id = pup.secondary_fuel_id
            """
        )
        tx.execute(
            f"""
            CREATE OR REPLACE VIEW assistant_physical_unit AS
            SELECT pu.physical_unit_id, pu.physical_code, pu.physical_name,
                   u.unit_id, u.unit_code, u.unit_name, p.plant_name,
                   tt.type_code AS tech_type_code, tt.type_name AS tech_type_name,
                   pup.status, pup.capacity_mw, pup.effective_from, pup.effective_to,
                   pf.fuel_code AS primary_fuel_code, pf.fuel_name AS primary_fuel_name,
                   sf.fuel_name AS secondary_fuel_name, pf.outage_exempt
            FROM physical_unit pu
            JOIN unit u ON u.unit_id = pu.unit_id
            JOIN plant p ON p.plant_id = u.plant_id
            LEFT JOIN unit_tech_type tt ON tt.tech_type_id = pu.tech_type_id
            LEFT JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
              AND {COVERS_TODAY}
            LEFT JOIN fuel pf ON pf.fuel_id = pup.primary_fuel_id
            LEFT JOIN fuel sf ON sf.fuel_id = pup.secondary_fuel_id
            """
        )
        tx.execute(
            f"""
            CREATE OR REPLACE VIEW assistant_unit AS
            SELECT u.unit_id, u.unit_code, u.unit_name, p.plant_code, p.plant_name,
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
            JOIN plant p ON p.plant_id = u.plant_id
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
            """
        )
    print("optional physical period start ready")


if __name__ == "__main__":
    main()
