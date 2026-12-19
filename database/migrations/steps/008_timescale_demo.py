import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    rows = db_manager.query(
        "SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb') AS ok"
    )
    if not rows or not rows[0]["ok"]:
        raise SystemExit("尚未安裝 TimescaleDB extension，請先完成基礎設施安裝")
    db_manager.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS ts_demo_sample (
            ts          TIMESTAMPTZ NOT NULL,
            source      VARCHAR(64) NOT NULL,
            metric      VARCHAR(64) NOT NULL,
            value       DOUBLE PRECISION NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        """
        SELECT create_hypertable(
            'ts_demo_sample',
            'ts',
            if_not_exists => TRUE,
            migrate_data => TRUE
        )
        """
    )
    print("ts_demo_sample hypertable ready")


if __name__ == "__main__":
    main()
