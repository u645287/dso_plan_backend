import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        "ALTER TABLE unit ADD COLUMN IF NOT EXISTS secondary_fuel_id BIGINT REFERENCES fuel(fuel_id)"
    )
    db_manager.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_unit_secondary_fuel') THEN
                ALTER TABLE unit ADD CONSTRAINT ck_unit_secondary_fuel
                    CHECK (secondary_fuel_id IS NULL OR secondary_fuel_id <> primary_fuel_id);
            END IF;
        END $$
        """
    )
    if db_manager.query("SELECT to_regclass('unit_fuel') IS NOT NULL AS present")[0]["present"]:
        db_manager.execute(
            """
            UPDATE unit u SET secondary_fuel_id = (
                SELECT uf.fuel_id FROM unit_fuel uf JOIN fuel f ON f.fuel_id = uf.fuel_id
                WHERE uf.unit_id = u.unit_id AND uf.fuel_id <> u.primary_fuel_id
                ORDER BY f.stack_order DESC, f.sort_order
                LIMIT 1
            )
            WHERE u.secondary_fuel_id IS NULL
            """
        )
        db_manager.execute("DROP TABLE unit_fuel")
    print("unit secondary fuel ready")


if __name__ == "__main__":
    main()
