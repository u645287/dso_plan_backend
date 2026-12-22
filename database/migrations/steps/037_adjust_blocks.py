"""調整項改存工作區與 commit 快照，並移除情境內的調整項表。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        "ALTER TABLE outage_workspace ADD COLUMN IF NOT EXISTS adjustments JSONB NOT NULL DEFAULT '[]'"
    )
    db_manager.execute("DROP TABLE IF EXISTS reserve_adjustment_period")
    db_manager.execute("DROP TABLE IF EXISTS reserve_adjustment")
    print("adjust blocks ready")


if __name__ == "__main__":
    main()
