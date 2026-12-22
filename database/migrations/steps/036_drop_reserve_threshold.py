"""移除備轉容量門檻期間覆寫表，全年改用情境預設門檻。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute("DROP TABLE IF EXISTS reserve_threshold")
    print("reserve_threshold dropped")


if __name__ == "__main__":
    main()
