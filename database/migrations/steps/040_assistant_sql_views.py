"""更新助理唯讀檢視：虛擬機組、實體機組，並移除 GDIS 歸戶檢視。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

VIEWS = (
    """
    CREATE OR REPLACE VIEW assistant_unit AS
    SELECT u.unit_id, u.unit_code, u.unit_name, p.plant_code, p.plant_name,
           u.ownership, u.review_pending, u.review_note,
           tt.type_code AS tech_type_code, tt.type_name AS tech_type_name,
           up.status, up.effective_from, up.effective_to,
           pf.fuel_code AS primary_fuel_code, pf.fuel_name AS primary_fuel_name,
           sf.fuel_name AS secondary_fuel_name, pf.outage_exempt,
           (
             SELECT COALESCE(SUM(pup.capacity_mw), 0)
             FROM physical_unit pu
             JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
             WHERE pu.unit_id = u.unit_id
               AND pup.effective_from <= CURRENT_DATE
               AND (pup.effective_to IS NULL OR CURRENT_DATE < pup.effective_to)
           ) AS capacity_mw
    FROM unit u
    JOIN plant p ON p.plant_id = u.plant_id
    LEFT JOIN unit_tech_type tt ON tt.tech_type_id = u.tech_type_id
    LEFT JOIN unit_period up ON up.unit_id = u.unit_id
      AND up.effective_from <= CURRENT_DATE
      AND (up.effective_to IS NULL OR CURRENT_DATE < up.effective_to)
    LEFT JOIN fuel pf ON pf.fuel_id = up.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = up.secondary_fuel_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_unit_period AS
    SELECT u.unit_id, u.unit_code, u.unit_name, p.plant_name,
           up.effective_from, up.effective_to, up.status,
           pf.fuel_name AS primary_fuel_name, sf.fuel_name AS secondary_fuel_name,
           pf.outage_exempt
    FROM unit_period up
    JOIN unit u ON u.unit_id = up.unit_id
    JOIN plant p ON p.plant_id = u.plant_id
    JOIN fuel pf ON pf.fuel_id = up.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = up.secondary_fuel_id
    """,
    """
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
      AND pup.effective_from <= CURRENT_DATE
      AND (pup.effective_to IS NULL OR CURRENT_DATE < pup.effective_to)
    LEFT JOIN fuel pf ON pf.fuel_id = pup.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = pup.secondary_fuel_id
    """,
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
    """,
    """
    CREATE OR REPLACE VIEW assistant_gdis_link AS
    SELECT l.gdis_unit_id, l.unit_id, u.unit_code, u.unit_name, l.link_role,
           l.unit_number, l.unit_name AS gdis_unit_name
    FROM gdis_unit_link l
    LEFT JOIN unit u ON u.unit_id = l.unit_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_outage_block AS
    SELECT r.plan_year, f.ref_type, f.name AS ref_name, c.commit_id,
           blk ->> 'block_id' AS block_id,
           NULLIF(blk ->> 'unit_id', '')::bigint AS physical_unit_id,
           pu.physical_code, pu.physical_name, u.unit_code, u.unit_name, p.plant_name,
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
    LEFT JOIN plant p ON p.plant_id = u.plant_id
    """,
)


def main() -> None:
    db_manager.execute("DROP VIEW IF EXISTS assistant_gdis_factory_map")
    db_manager.execute("DROP VIEW IF EXISTS assistant_unit")
    db_manager.execute("DROP VIEW IF EXISTS assistant_unit_period")
    db_manager.execute("DROP VIEW IF EXISTS assistant_outage_block")
    for sql in VIEWS:
        db_manager.execute(sql)
    print("assistant sql views ready")


if __name__ == "__main__":
    main()
