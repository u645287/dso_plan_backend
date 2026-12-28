"""虛擬機組的廠址縣市與引接縣市，預設沿用所屬電廠。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute(
            """
            ALTER TABLE unit
                ADD COLUMN location_override BOOLEAN NOT NULL DEFAULT FALSE,
                ADD COLUMN county VARCHAR(16) REFERENCES county(county_name) ON UPDATE CASCADE,
                ADD COLUMN grid_county VARCHAR(16) REFERENCES county(county_name) ON UPDATE CASCADE,
                ADD COLUMN grid_county_reason VARCHAR(500),
                ADD CONSTRAINT unit_grid_county_check CHECK (
                    (grid_county IS NULL AND grid_county_reason IS NULL)
                    OR
                    (county IS NOT NULL AND grid_county IS NOT NULL AND (
                        (grid_county = county AND grid_county_reason IS NULL)
                        OR
                        (grid_county <> county AND grid_county_reason IS NOT NULL
                         AND length(trim(grid_county_reason)) > 0)
                    ))
                )
            """
        )
        tx.execute(
            """
            CREATE VIEW assistant_unit_region AS
            SELECT u.unit_id, u.unit_code, u.unit_name, p.plant_id, p.plant_name,
                   s.scenario_id, s.scenario_name,
                   NOT u.location_override AS location_inherited,
                   CASE WHEN u.location_override THEN u.county ELSE p.county END AS county,
                   sr.region_name AS site_region,
                   CASE WHEN u.location_override THEN u.grid_county ELSE p.grid_county END AS grid_county,
                   gr.region_name AS grid_region,
                   CASE WHEN u.location_override THEN u.grid_county_reason ELSE p.grid_county_reason END
                       AS grid_county_reason
            FROM unit u
            JOIN plant p ON p.plant_id = u.plant_id
            CROSS JOIN region_scenario s
            LEFT JOIN county c
                ON c.county_name = CASE WHEN u.location_override THEN u.county ELSE p.county END
            LEFT JOIN scenario_county sc ON sc.scenario_id = s.scenario_id AND sc.county_id = c.county_id
            LEFT JOIN region sr ON sr.region_code = sc.region_code
            LEFT JOIN county gc
                ON gc.county_name = CASE WHEN u.location_override THEN u.grid_county ELSE p.grid_county END
            LEFT JOIN scenario_county gsc ON gsc.scenario_id = s.scenario_id AND gsc.county_id = gc.county_id
            LEFT JOIN region gr ON gr.region_code = gsc.region_code
            """
        )
    print("virtual unit counties ready")


if __name__ == "__main__":
    main()
