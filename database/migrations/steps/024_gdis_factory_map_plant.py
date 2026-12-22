import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute("ALTER TABLE gdis_factory_map DROP CONSTRAINT IF EXISTS gdis_factory_map_pkey")
    db_manager.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'gdis_factory_map_pkey'
            ) THEN
                ALTER TABLE gdis_factory_map
                    ADD CONSTRAINT gdis_factory_map_pkey PRIMARY KEY (factory_id, plant_code);
            END IF;
        END $$
        """
    )
    print("gdis factory map plant key ready")


if __name__ == "__main__":
    main()
