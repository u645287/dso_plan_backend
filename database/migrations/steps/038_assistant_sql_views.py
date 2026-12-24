"""助理唯讀檢視：JOIN 與生效期間判斷寫在檢視裡，供受控 Text-to-SQL 使用。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

VIEWS = (
    """
    CREATE OR REPLACE VIEW assistant_fuel AS
    SELECT fuel_id, fuel_code, fuel_name, category, outage_exempt, stack_order
    FROM fuel
    """,
    """
    CREATE OR REPLACE VIEW assistant_plant AS
    SELECT p.plant_id, p.plant_code, p.plant_name, p.ownership,
           EXISTS (
               SELECT 1 FROM plant_period pp
               WHERE pp.plant_id = p.plant_id
                 AND pp.effective_from <= CURRENT_DATE
                 AND (pp.effective_to IS NULL OR CURRENT_DATE < pp.effective_to)
           ) AS active_today
    FROM plant p
    """,
    """
    CREATE OR REPLACE VIEW assistant_plant_period AS
    SELECT p.plant_id, p.plant_code, p.plant_name, pp.effective_from, pp.effective_to
    FROM plant_period pp
    JOIN plant p ON p.plant_id = pp.plant_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_unit AS
    SELECT u.unit_id, u.unit_code, u.unit_name, p.plant_code, p.plant_name,
           u.ownership, u.review_pending, u.review_note,
           up.status, up.capacity_mw, up.effective_from, up.effective_to,
           pf.fuel_code AS primary_fuel_code, pf.fuel_name AS primary_fuel_name,
           sf.fuel_name AS secondary_fuel_name, pf.outage_exempt
    FROM unit u
    JOIN plant p ON p.plant_id = u.plant_id
    LEFT JOIN unit_period up ON up.unit_id = u.unit_id
      AND up.effective_from <= CURRENT_DATE
      AND (up.effective_to IS NULL OR CURRENT_DATE < up.effective_to)
    LEFT JOIN fuel pf ON pf.fuel_id = up.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = up.secondary_fuel_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_unit_period AS
    SELECT u.unit_id, u.unit_code, u.unit_name, p.plant_name,
           up.effective_from, up.effective_to, up.status, up.capacity_mw,
           pf.fuel_name AS primary_fuel_name, sf.fuel_name AS secondary_fuel_name,
           pf.outage_exempt
    FROM unit_period up
    JOIN unit u ON u.unit_id = up.unit_id
    JOIN plant p ON p.plant_id = u.plant_id
    JOIN fuel pf ON pf.fuel_id = up.primary_fuel_id
    LEFT JOIN fuel sf ON sf.fuel_id = up.secondary_fuel_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_unit_meter AS
    SELECT u.unit_id, u.unit_code, u.unit_name, m.elec_id
    FROM unit_meter m
    JOIN unit u ON u.unit_id = m.unit_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_gdis_link AS
    SELECT l.gdis_unit_id, l.unit_id, u.unit_code, u.unit_name, l.link_role,
           l.unit_number, l.unit_name AS gdis_unit_name
    FROM gdis_unit_link l
    LEFT JOIN unit u ON u.unit_id = l.unit_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_gdis_factory_map AS
    SELECT factory_id, factory_name, plant_code, plant_name, confirmed
    FROM gdis_factory_map
    """,
    """
    CREATE OR REPLACE VIEW assistant_outage_year AS
    SELECT plan_year, title, created_by, created_at
    FROM outage_repo
    """,
    """
    CREATE OR REPLACE VIEW assistant_outage_ref AS
    SELECT r.plan_year, f.ref_type, f.name AS ref_name, f.commit_id, f.updated_by, f.updated_at
    FROM outage_ref f
    JOIN outage_repo r ON r.repo_id = f.repo_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_outage_commit AS
    SELECT r.plan_year, c.commit_id, c.message, c.author, c.created_at,
           jsonb_array_length(COALESCE(c.snapshot -> 'blocks', '[]'::jsonb)) AS block_count,
           jsonb_array_length(COALESCE(c.snapshot -> 'adjustments', '[]'::jsonb)) AS adjust_count
    FROM outage_commit c
    JOIN outage_repo r ON r.repo_id = c.repo_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_outage_block AS
    SELECT r.plan_year, f.ref_type, f.name AS ref_name, c.commit_id,
           blk ->> 'block_id' AS block_id,
           NULLIF(blk ->> 'unit_id', '')::bigint AS unit_id,
           u.unit_code, u.unit_name, p.plant_name,
           (blk ->> 'start')::date AS start_date,
           (blk ->> 'end')::date AS end_exclusive,
           NULLIF(blk ->> 'outage_mw', '')::numeric AS outage_mw,
           COALESCE(blk ->> 'note', '') AS note
    FROM outage_repo r
    JOIN outage_ref f ON f.repo_id = r.repo_id
    JOIN outage_commit c ON c.commit_id = f.commit_id
    CROSS JOIN LATERAL jsonb_array_elements(COALESCE(c.snapshot -> 'blocks', '[]'::jsonb)) AS blk
    LEFT JOIN unit u ON u.unit_id = NULLIF(blk ->> 'unit_id', '')::bigint
    LEFT JOIN plant p ON p.plant_id = u.plant_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_outage_adjust AS
    SELECT r.plan_year, f.ref_type, f.name AS ref_name, c.commit_id,
           adj ->> 'adj_id' AS adj_id,
           adj ->> 'name' AS name,
           (adj ->> 'start')::date AS start_date,
           (adj ->> 'end')::date AS end_exclusive,
           NULLIF(adj ->> 'day_mw', '')::numeric AS day_mw,
           NULLIF(adj ->> 'night_mw', '')::numeric AS night_mw,
           COALESCE(adj ->> 'note', '') AS note
    FROM outage_repo r
    JOIN outage_ref f ON f.repo_id = r.repo_id
    JOIN outage_commit c ON c.commit_id = f.commit_id
    CROSS JOIN LATERAL jsonb_array_elements(COALESCE(c.snapshot -> 'adjustments', '[]'::jsonb)) AS adj
    """,
    """
    CREATE OR REPLACE VIEW assistant_reserve_scenario AS
    SELECT scenario_id, year, name, note, default_threshold_pct
    FROM reserve_scenario
    """,
    """
    CREATE OR REPLACE VIEW assistant_reserve_demand AS
    SELECT d.scenario_id, s.year, s.name AS scenario_name,
           d.effective_from, d.effective_to,
           d.day_load_mw, d.night_load_mw,
           d.day_solar_mw, d.night_solar_mw, d.day_wind_mw, d.night_wind_mw
    FROM reserve_demand d
    JOIN reserve_scenario s ON s.scenario_id = d.scenario_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_user AS
    SELECT u.user_id, u.account, u.user_name, r.role_code, r.role_name,
           u.is_active, u.must_change_password
    FROM "user" u
    JOIN role r ON r.role_id = u.role_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_role AS
    SELECT role_id, role_code, role_name
    FROM role
    """,
    """
    CREATE OR REPLACE VIEW assistant_role_permission AS
    SELECT r.role_code, r.role_name, p.permission_name, p.display_name
    FROM role_permission rp
    JOIN role r ON r.role_id = rp.role_id
    JOIN permission p ON p.permission_id = rp.permission_id
    """,
    """
    CREATE OR REPLACE VIEW assistant_audit AS
    SELECT audit_id, actor, action, target, detail, ip, created_at
    FROM audit_logs
    """,
    """
    CREATE OR REPLACE VIEW assistant_api_key AS
    SELECT api_key_id, name, key_prefix, scopes, revoked_at,
           effective_from, effective_to, last_used_at
    FROM api_key
    """,
)


def main() -> None:
    for sql in VIEWS:
        db_manager.execute(sql)
    print("assistant sql views ready")


if __name__ == "__main__":
    main()
