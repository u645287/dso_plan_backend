"""電廠新增縣市、區域與手動修正區域的原因。"""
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
                ADD COLUMN IF NOT EXISTS county VARCHAR(16),
                ADD COLUMN IF NOT EXISTS region VARCHAR(16),
                ADD COLUMN IF NOT EXISTS region_override_reason VARCHAR(500)
            """
        )
        tx.execute("ALTER TABLE plant DROP CONSTRAINT IF EXISTS plant_region_check")
        tx.execute(
            """
            ALTER TABLE plant ADD CONSTRAINT plant_region_check CHECK (
                (county IS NULL AND region IS NULL AND region_override_reason IS NULL)
                OR
                (county IS NOT NULL AND region IS NOT NULL
                 AND region IN ('north', 'central', 'south', 'east', 'kinma'))
            )
            """
        )
        tx.execute(
            """
            CREATE OR REPLACE VIEW assistant_plant AS
            SELECT p.plant_id, p.plant_code, p.plant_name, p.ownership,
                   EXISTS (
                       SELECT 1 FROM plant_period pp
                       WHERE pp.plant_id = p.plant_id
                         AND pp.effective_from <= CURRENT_DATE
                         AND (pp.effective_to IS NULL OR CURRENT_DATE < pp.effective_to)
                   ) AS active_today,
                   p.county,
                   CASE p.region
                       WHEN 'north' THEN '北部區域'
                       WHEN 'central' THEN '中部區域'
                       WHEN 'south' THEN '南部區域'
                       WHEN 'east' THEN '東部區域'
                       WHEN 'kinma' THEN '金馬地區'
                   END AS region,
                   p.region_override_reason
            FROM plant p
            """
        )
    print("plant county and region added")


if __name__ == "__main__":
    main()
