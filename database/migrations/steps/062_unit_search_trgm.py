"""機組搜尋改走 trigram 索引。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_plant_code_trgm ON plant USING gin (lower(plant_code) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_plant_name_trgm ON plant USING gin (lower(plant_name) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_unit_code_trgm ON unit USING gin (lower(unit_code) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_unit_name_trgm ON unit USING gin (lower(unit_name) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_unit_review_note_trgm ON unit USING gin (lower(COALESCE(review_note, '')) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_unit_meter_elec_trgm ON unit_meter USING gin (lower(elec_id) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_gdis_link_number_trgm ON gdis_unit_link USING gin (lower(COALESCE(unit_number, '')) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_gdis_link_name_trgm ON gdis_unit_link USING gin (lower(COALESCE(unit_name, '')) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_physical_code_trgm ON physical_unit USING gin (lower(physical_code) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_physical_name_trgm ON physical_unit USING gin (lower(physical_name) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_fuel_name_trgm ON fuel USING gin (lower(fuel_name) gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_tech_type_name_trgm ON unit_tech_type USING gin (lower(type_name) gin_trgm_ops)",
)


def main() -> None:
    with db_manager.transaction() as tx:
        tx.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        for sql in INDEXES:
            tx.execute(sql)


if __name__ == "__main__":
    main()
