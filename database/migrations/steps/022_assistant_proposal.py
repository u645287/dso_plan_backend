import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        ALTER TABLE assistant_message
        ADD COLUMN IF NOT EXISTS proposals JSONB NOT NULL DEFAULT '[]'
        """
    )
    print("assistant proposals ready")


if __name__ == "__main__":
    main()
