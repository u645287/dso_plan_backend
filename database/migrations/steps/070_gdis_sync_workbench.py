"""GDIS 同步工作台：擴充確認清單類型與批次摘要。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute("ALTER TABLE gdis_sync_item ALTER COLUMN item_kind TYPE VARCHAR(16)")
    db_manager.execute("ALTER TABLE gdis_sync_batch ADD COLUMN IF NOT EXISTS attach_count INTEGER NOT NULL DEFAULT 0")
    db_manager.execute("ALTER TABLE gdis_sync_batch ADD COLUMN IF NOT EXISTS plant_count INTEGER NOT NULL DEFAULT 0")
    db_manager.execute("ALTER TABLE gdis_sync_batch ADD COLUMN IF NOT EXISTS manual_count INTEGER NOT NULL DEFAULT 0")
    db_manager.execute(
        """
        UPDATE cron_jobs
        SET name = 'GDIS 同步'
        WHERE job_code = 'gdis_purchase_sync'
        """
    )
    print("gdis sync workbench ready")


if __name__ == "__main__":
    main()
