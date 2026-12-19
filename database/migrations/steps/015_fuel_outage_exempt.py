import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

OUTAGE_EXEMPT = ("wind", "solar", "bess")


def main() -> None:
    db_manager.execute("ALTER TABLE fuel ADD COLUMN IF NOT EXISTS outage_exempt BOOLEAN NOT NULL DEFAULT false")
    db_manager.execute(
        "UPDATE fuel SET outage_exempt = true WHERE fuel_code = ANY(string_to_array(:codes, ','))",
        {"codes": ",".join(OUTAGE_EXEMPT)},
    )
    print("fuel outage_exempt ready")


if __name__ == "__main__":
    main()
