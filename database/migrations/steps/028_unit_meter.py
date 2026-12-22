"""機組電號：一部機組可存多筆，供之後一對多抓取。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS unit_meter (
            meter_id        BIGSERIAL PRIMARY KEY,
            unit_id         BIGINT NOT NULL REFERENCES unit(unit_id) ON DELETE CASCADE,
            electricity_no  VARCHAR(32) NOT NULL,
            UNIQUE (electricity_no),
            UNIQUE (unit_id, electricity_no)
        )
        """
    )
    db_manager.execute("CREATE INDEX IF NOT EXISTS ix_unit_meter_unit ON unit_meter(unit_id)")
    db_manager.execute(
        """
        INSERT INTO unit_meter (unit_id, electricity_no)
        SELECT DISTINCT l.unit_id, btrim(l.electricity_no)
        FROM gdis_unit_link l
        WHERE l.unit_id IS NOT NULL
          AND l.electricity_no IS NOT NULL
          AND btrim(l.electricity_no) <> ''
        ON CONFLICT (electricity_no) DO NOTHING
        """
    )
    print("unit meters ready")


if __name__ == "__main__":
    main()
