"""電廠新增 site_kind；購電整合不再當成民營電廠。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute(
            """
            ALTER TABLE plant
            ADD COLUMN IF NOT EXISTS site_kind VARCHAR(16) NOT NULL DEFAULT 'plant'
            """
        )
        tx.execute("ALTER TABLE plant DROP CONSTRAINT IF EXISTS plant_site_kind_check")
        tx.execute(
            """
            ALTER TABLE plant
            ADD CONSTRAINT plant_site_kind_check
            CHECK (site_kind IN ('plant', 'purchase'))
            """
        )
        tx.execute("ALTER TABLE plant DROP CONSTRAINT IF EXISTS plant_ownership_check")
        tx.execute("ALTER TABLE plant ALTER COLUMN ownership DROP NOT NULL")
        tx.execute(
            """
            UPDATE plant
            SET site_kind = 'purchase',
                ownership = NULL,
                plant_name = '購電整合',
                updated_at = now()
            WHERE plant_code = 'PURCHASE'
            """
        )
        tx.execute("ALTER TABLE plant DROP CONSTRAINT IF EXISTS plant_ownership_site_check")
        tx.execute(
            """
            ALTER TABLE plant
            ADD CONSTRAINT plant_ownership_site_check
            CHECK (
                (site_kind = 'plant' AND ownership IN ('own', 'ipp'))
                OR (site_kind = 'purchase' AND ownership IS NULL)
            )
            """
        )
        tx.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS ux_plant_one_purchase
            ON plant (site_kind)
            WHERE site_kind = 'purchase'
            """
        )
        tx.execute("DROP VIEW IF EXISTS assistant_plant")
        tx.execute(
            """
            CREATE VIEW assistant_plant AS
            SELECT p.plant_id, p.plant_code, p.plant_name, p.ownership, p.site_kind,
                   EXISTS (
                       SELECT 1 FROM plant_period pp
                       WHERE pp.plant_id = p.plant_id
                         AND pp.effective_from <= CURRENT_DATE
                         AND (pp.effective_to IS NULL OR CURRENT_DATE < pp.effective_to)
                   ) AS active_today,
                   p.county, p.grid_county, p.grid_county_reason, p.grid_connection
            FROM plant p
            """
        )
    print("plant site_kind ready")


if __name__ == "__main__":
    main()
