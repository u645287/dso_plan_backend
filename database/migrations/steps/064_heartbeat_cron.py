"""示範心跳改為每 15 分鐘一次。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        UPDATE cron_jobs
        SET cron_expr = '*/15 * * * *', updated_at = now()
        WHERE job_code = 'demo_heartbeat'
        """
    )
    print("demo_heartbeat cron updated")


if __name__ == "__main__":
    main()
