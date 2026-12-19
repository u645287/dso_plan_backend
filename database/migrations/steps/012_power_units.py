import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

# (code, name, category, stack_order, light, dark, light_opacity, dark_opacity, hatched, sort)
FUELS = (
    ("nuclear", "核能發電 (Nuclear)", "核能", 1, "#7C3AED", "#8B5CF6", 100, 100, False, 10),
    ("coal", "燃煤 (Coal)", "傳統火力", 2, "#374151", "#6B7280", 100, 100, False, 20),
    ("cogen", "汽電共生 (Cogen)", "傳統火力", 3, "#64748B", "#94A3B8", 100, 100, False, 30),
    ("gas", "燃氣 / LNG (Gas)", "傳統火力", 4, "#F97316", "#FB923C", 100, 100, False, 40),
    ("oil", "燃油 / 輕柴油 (Oil)", "傳統火力", 5, "#991B1B", "#DC2626", 100, 100, False, 50),
    ("biomass", "生質能 / 廢棄物 (Biomass)", "再生能源", 6, "#15803D", "#22C55E", 100, 100, False, 60),
    ("geothermal", "地熱 / 其他綠能 (Geothermal)", "再生能源", 7, "#0D9488", "#2DD4BF", 100, 100, False, 70),
    ("hydro", "慣常水力 (Hydro)", "水力資源", 8, "#1D4ED8", "#3B82F6", 100, 100, False, 80),
    ("pumped_storage", "抽蓄 (Pumped Storage)", "水力儲能", 9, "#38BDF8", "#7DD3FC", 100, 100, False, 90),
    ("wind", "風力發電 (Wind)", "再生能源", 10, "#06B6D4", "#22D3EE", 100, 100, False, 100),
    ("solar", "太陽光電 (Solar)", "再生能源", 11, "#F59E0B", "#FBBF24", 100, 100, False, 110),
    ("bess", "儲能 (BESS)", "電池儲能", 12, "#EC4899", "#F472B6", 100, 100, False, 120),
)


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS fuel (
            fuel_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            fuel_code       VARCHAR(32) NOT NULL UNIQUE,
            fuel_name       VARCHAR(64) NOT NULL,
            category        VARCHAR(32) NOT NULL,
            stack_order     INTEGER NOT NULL DEFAULT 0,
            light_color     CHAR(7) NOT NULL,
            dark_color      CHAR(7) NOT NULL,
            light_opacity   SMALLINT NOT NULL DEFAULT 100 CHECK (light_opacity BETWEEN 1 AND 100),
            dark_opacity    SMALLINT NOT NULL DEFAULT 100 CHECK (dark_opacity BETWEEN 1 AND 100),
            hatched         BOOLEAN NOT NULL DEFAULT false,
            sort_order      INTEGER NOT NULL DEFAULT 0,
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS plant (
            plant_id    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            plant_code  VARCHAR(32) NOT NULL UNIQUE,
            plant_name  VARCHAR(64) NOT NULL,
            ownership   VARCHAR(8) NOT NULL DEFAULT 'own' CHECK (ownership IN ('own', 'ipp')),
            sort_order  INTEGER NOT NULL DEFAULT 0,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS plant_period (
            period_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            plant_id        UUID NOT NULL REFERENCES plant(plant_id) ON DELETE CASCADE,
            effective_from  DATE NOT NULL,
            effective_to    DATE,
            CHECK (effective_to IS NULL OR effective_to > effective_from)
        )
        """
    )
    db_manager.execute(
        "CREATE INDEX IF NOT EXISTS ix_plant_period_plant ON plant_period(plant_id, effective_from)"
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS unit (
            unit_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            plant_id         UUID NOT NULL REFERENCES plant(plant_id),
            unit_code        VARCHAR(32) NOT NULL UNIQUE,
            unit_name        VARCHAR(64) NOT NULL,
            primary_fuel_id  UUID NOT NULL REFERENCES fuel(fuel_id),
            sort_order       INTEGER NOT NULL DEFAULT 0,
            updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS unit_fuel (
            unit_id  UUID NOT NULL REFERENCES unit(unit_id) ON DELETE CASCADE,
            fuel_id  UUID NOT NULL REFERENCES fuel(fuel_id),
            PRIMARY KEY (unit_id, fuel_id)
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS unit_period (
            period_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            unit_id         UUID NOT NULL REFERENCES unit(unit_id) ON DELETE CASCADE,
            effective_from  DATE NOT NULL,
            effective_to    DATE,
            status          VARCHAR(16) NOT NULL CHECK (status IN ('test', 'commercial')),
            capacity_mw     NUMERIC(10, 2) NOT NULL CHECK (capacity_mw > 0),
            CHECK (effective_to IS NULL OR effective_to > effective_from)
        )
        """
    )
    db_manager.execute(
        "CREATE INDEX IF NOT EXISTS ix_unit_period_unit ON unit_period(unit_id, effective_from)"
    )
    for row in FUELS:
        code, name, category, stack, light, dark, lop, dop, hatched, sort = row
        db_manager.execute(
            """
            INSERT INTO fuel (
                fuel_code, fuel_name, category, stack_order,
                light_color, dark_color, light_opacity, dark_opacity, hatched, sort_order
            )
            VALUES (:code, :name, :category, :stack, :light, :dark, :lop, :dop, :hatched, :sort)
            ON CONFLICT (fuel_code) DO NOTHING
            """,
            {
                "code": code,
                "name": name,
                "category": category,
                "stack": stack,
                "light": light,
                "dark": dark,
                "lop": lop,
                "dop": dop,
                "hatched": hatched,
                "sort": sort,
            },
        )
    print("power units ready")


if __name__ == "__main__":
    main()
