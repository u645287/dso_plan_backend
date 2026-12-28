"""虛擬機組不再保存生效期間；期間、狀態、燃料與容量改由實體機組承擔。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

UNIT_VIEW = """
CREATE OR REPLACE VIEW assistant_unit AS
SELECT u.unit_id, u.unit_code, u.unit_name, p.plant_code, p.plant_name,
       u.ownership, u.review_pending, u.review_note,
       tt.type_code AS tech_type_code, tt.type_name AS tech_type_name,
       snap.status,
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
LEFT JOIN LATERAL (
  SELECT pup.status, pup.primary_fuel_id, pup.secondary_fuel_id
  FROM physical_unit pu
  JOIN physical_unit_period pup ON pup.physical_unit_id = pu.physical_unit_id
  WHERE pu.unit_id = u.unit_id
    AND pup.effective_from <= CURRENT_DATE
    AND (pup.effective_to IS NULL OR CURRENT_DATE < pup.effective_to)
  ORDER BY CASE pup.status WHEN 'commercial' THEN 0 ELSE 1 END,
           pu.sort_order, pu.physical_unit_id
  LIMIT 1
) snap ON true
LEFT JOIN fuel pf ON pf.fuel_id = snap.primary_fuel_id
LEFT JOIN fuel sf ON sf.fuel_id = snap.secondary_fuel_id
"""


def main() -> None:
    db_manager.execute("DROP VIEW IF EXISTS assistant_unit_period")
    db_manager.execute("DROP VIEW IF EXISTS assistant_unit")
    db_manager.execute(UNIT_VIEW)
    db_manager.execute("DROP TABLE IF EXISTS unit_period")
    print("virtual unit periods removed")


if __name__ == "__main__":
    main()
