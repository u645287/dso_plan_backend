"""東興水力機組改掛東部發電廠。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402
from repository.gdis_catalog import resolve_manager  # noqa: E402


def _plant_id(code: str, name: str) -> str:
    existing = db_manager.query(
        "SELECT plant_id FROM plant WHERE plant_code = :c",
        {"c": code},
    )
    if existing:
        plant_id = existing[0]["plant_id"]
        db_manager.execute(
            "UPDATE plant SET plant_name = :n, ownership = 'own', updated_at = now() WHERE plant_id = :id",
            {"n": name, "id": plant_id},
        )
        return str(plant_id)
    row = db_manager.execute_returning(
        """
        INSERT INTO plant (plant_code, plant_name, ownership, sort_order)
        VALUES (:c, :n, 'own', 0)
        RETURNING plant_id
        """,
        {"c": code, "n": name},
    )
    return str(row["plant_id"])


def _move_dongxing(east_id: str) -> None:
    rows = db_manager.query(
        """
        SELECT u.unit_id, u.unit_name, p.plant_code, p.plant_name, f.fuel_code
        FROM unit u
        JOIN plant p ON p.plant_id = u.plant_id
        JOIN fuel f ON f.fuel_id = u.primary_fuel_id
        WHERE p.plant_code = 'TAITUNG' OR u.unit_name = '東興'
        """
    )
    for row in rows:
        resolved = resolve_manager(
            {"plant_code": row["plant_code"], "plant_name": row["plant_name"]},
            row["fuel_code"],
            row["unit_name"],
            row["plant_name"],
        )
        if resolved["plant_code"] != "EAST" or row["plant_code"] == "EAST":
            continue
        db_manager.execute(
            "UPDATE unit SET plant_id = :p, updated_at = now() WHERE unit_id = :u",
            {"p": east_id, "u": row["unit_id"]},
        )


def _refresh_east_period(east_id: str) -> None:
    start = db_manager.query(
        """
        SELECT MIN(per.effective_from) AS start_on
        FROM unit u
        JOIN unit_period per ON per.unit_id = u.unit_id
        WHERE u.plant_id = :id
        """,
        {"id": east_id},
    )
    start_on = start[0]["start_on"] if start else None
    if not start_on:
        return
    db_manager.execute("DELETE FROM plant_period WHERE plant_id = :id", {"id": east_id})
    db_manager.execute(
        """
        INSERT INTO plant_period (plant_id, effective_from, effective_to)
        VALUES (:id, :f, NULL)
        """,
        {"id": east_id, "f": start_on},
    )


def _drop_taitung() -> None:
    rows = db_manager.query(
        """
        SELECT p.plant_id
        FROM plant p
        LEFT JOIN unit u ON u.plant_id = p.plant_id
        WHERE p.plant_code = 'TAITUNG' AND u.unit_id IS NULL
        """
    )
    for row in rows:
        db_manager.execute("DELETE FROM plant_period WHERE plant_id = :id", {"id": row["plant_id"]})
        db_manager.execute("DELETE FROM plant WHERE plant_id = :id", {"id": row["plant_id"]})
    db_manager.execute("DELETE FROM gdis_factory_map WHERE plant_code = 'TAITUNG'")


def _refresh_east_factory_map() -> None:
    rows = db_manager.query(
        """
        SELECT DISTINCT l.factory_id, p.plant_code, p.plant_name,
               COALESCE(
                   (SELECT m.factory_name FROM gdis_factory_map m WHERE m.factory_id = l.factory_id LIMIT 1),
                   p.plant_name
               ) AS factory_name
        FROM gdis_unit_link l
        JOIN unit u ON u.unit_id = l.unit_id
        JOIN plant p ON p.plant_id = u.plant_id
        WHERE u.unit_name = '東興' AND l.factory_id IS NOT NULL
        """
    )
    for row in rows:
        db_manager.execute(
            """
            INSERT INTO gdis_factory_map (factory_id, factory_name, plant_code, plant_name, confirmed)
            VALUES (:id, :n, :c, :p, true)
            ON CONFLICT (factory_id, plant_code) DO UPDATE
            SET factory_name = EXCLUDED.factory_name,
                plant_name = EXCLUDED.plant_name,
                confirmed = true,
                updated_at = now()
            """,
            {
                "id": row["factory_id"],
                "n": str(row["factory_name"])[:128],
                "c": row["plant_code"],
                "p": row["plant_name"],
            },
        )


def main() -> None:
    east_id = _plant_id("EAST", "東部發電廠")
    _move_dongxing(east_id)
    _refresh_east_period(east_id)
    _drop_taitung()
    _refresh_east_factory_map()
    print("dongxing hydro moved to east power plant")


if __name__ == "__main__":
    main()
