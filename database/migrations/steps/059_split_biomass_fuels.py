"""把生質能／廢棄物燃料拆成生質能、廢棄物、垃圾、沼氣。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

NEW_FUELS = (
    {
        "fuel_code": "waste",
        "fuel_name": "廢棄物",
        "category": "再生能源",
        "stack_order": 7,
        "sort_order": 70,
        "outage_exempt": False,
        "light_color": "#A16207",
        "dark_color": "#CA8A04",
        "light_opacity": 100,
        "dark_opacity": 100,
        "hatched": False,
    },
    {
        "fuel_code": "biogas",
        "fuel_name": "垃圾、沼氣",
        "category": "再生能源",
        "stack_order": 8,
        "sort_order": 80,
        "outage_exempt": False,
        "light_color": "#4D7C0F",
        "dark_color": "#A3E635",
        "light_opacity": 100,
        "dark_opacity": 100,
        "hatched": False,
    },
)


def main() -> None:
    with db_manager.transaction() as tx:
        biomass = tx.query(
            "SELECT fuel_id, fuel_name FROM fuel WHERE fuel_code = 'biomass' FOR UPDATE"
        )
        if not biomass:
            raise RuntimeError("找不到燃料 biomass")
        tx.execute(
            """
            UPDATE fuel
            SET fuel_name = '生質能', updated_at = now()
            WHERE fuel_code = 'biomass'
            """
        )
        existing = {
            row["fuel_code"]
            for row in tx.query("SELECT fuel_code FROM fuel WHERE fuel_code IN ('waste', 'biogas')")
        }
        missing = [row for row in NEW_FUELS if row["fuel_code"] not in existing]
        if not existing:
            tx.execute(
                """
                UPDATE fuel
                SET stack_order = stack_order + 2,
                    sort_order = sort_order + 20,
                    updated_at = now()
                WHERE stack_order >= 7
                """
            )
        for row in missing:
            tx.execute(
                """
                INSERT INTO fuel (
                    fuel_code, fuel_name, category, stack_order, sort_order, outage_exempt,
                    light_color, dark_color, light_opacity, dark_opacity, hatched
                )
                VALUES (
                    :fuel_code, :fuel_name, :category, :stack_order, :sort_order, :outage_exempt,
                    :light_color, :dark_color, :light_opacity, :dark_opacity, :hatched
                )
                """,
                row,
            )
    print("biomass fuels split")


if __name__ == "__main__":
    main()
