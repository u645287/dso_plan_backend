"""GDIS 對照的 UNIT_NUMBER 必須全域唯一。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_gdis_unit_link_unit_number
        ON gdis_unit_link (unit_number)
        WHERE unit_number IS NOT NULL AND btrim(unit_number) <> ''
        """
    )
    print("gdis unit_number unique ready")


if __name__ == "__main__":
    main()
