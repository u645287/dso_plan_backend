"""新增技術類別 Other，供非汽電共生的生質能、廢棄物、沼氣等使用。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        INSERT INTO unit_tech_type (type_code, type_name, sort_order)
        SELECT 'Other', 'Other', 110
        WHERE NOT EXISTS (
            SELECT 1 FROM unit_tech_type WHERE type_code = 'Other'
        )
        """
    )
    print("tech type Other ready")


if __name__ == "__main__":
    main()
