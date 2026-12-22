"""主燃料、次燃料改記在機組生效期間。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def _columns(table: str) -> set[str]:
    rows = db_manager.query(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = :t
        """,
        {"t": table},
    )
    return {r["column_name"] for r in rows}


def main() -> None:
    if "primary_fuel_id" not in _columns("unit_period"):
        db_manager.execute(
            "ALTER TABLE unit_period ADD COLUMN primary_fuel_id BIGINT REFERENCES fuel(fuel_id)"
        )
        db_manager.execute(
            "ALTER TABLE unit_period ADD COLUMN secondary_fuel_id BIGINT REFERENCES fuel(fuel_id)"
        )
    if "primary_fuel_id" in _columns("unit"):
        db_manager.execute(
            """
            UPDATE unit_period up
            SET primary_fuel_id = u.primary_fuel_id,
                secondary_fuel_id = u.secondary_fuel_id
            FROM unit u
            WHERE up.unit_id = u.unit_id
              AND up.primary_fuel_id IS NULL
            """
        )
        missing = db_manager.query("SELECT count(*) AS n FROM unit_period WHERE primary_fuel_id IS NULL")[0]["n"]
        if int(missing):
            raise SystemExit(f"仍有 {missing} 段生效期間沒有主燃料")
        db_manager.execute("ALTER TABLE unit_period ALTER COLUMN primary_fuel_id SET NOT NULL")
        db_manager.execute("ALTER TABLE unit DROP CONSTRAINT IF EXISTS ck_unit_secondary_fuel")
        db_manager.execute("ALTER TABLE unit DROP COLUMN IF EXISTS secondary_fuel_id")
        db_manager.execute("ALTER TABLE unit DROP COLUMN IF EXISTS primary_fuel_id")
    db_manager.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_unit_period_secondary_fuel') THEN
                ALTER TABLE unit_period ADD CONSTRAINT ck_unit_period_secondary_fuel
                    CHECK (secondary_fuel_id IS NULL OR secondary_fuel_id <> primary_fuel_id);
            END IF;
        END $$
        """
    )
    print("unit period fuel ready")


if __name__ == "__main__":
    main()
