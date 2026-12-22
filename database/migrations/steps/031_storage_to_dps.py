"""儲能機組改掛供電處。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

DPS_CODE = "DPS"
DPS_NAME = "供電處"
OLD_CODES = ("CHANGBINBESS", "DONGSHAN", "LONGTANBESS", "LUYUAN", "YANTIANBESS")


def _plant_id(code: str, name: str) -> int:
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
        return plant_id
    row = db_manager.execute_returning(
        """
        INSERT INTO plant (plant_code, plant_name, ownership, sort_order)
        VALUES (:c, :n, 'own', 0)
        RETURNING plant_id
        """,
        {"c": code, "n": name},
    )
    return row["plant_id"]


def _storage_units() -> list[dict]:
    return db_manager.query(
        """
        SELECT DISTINCT u.unit_id, u.unit_code, u.unit_name, p.plant_code
        FROM unit u
        JOIN plant p ON p.plant_id = u.plant_id
        JOIN unit_period up ON up.unit_id = u.unit_id
        JOIN fuel f ON f.fuel_id = up.primary_fuel_id
        WHERE f.fuel_code = 'bess'
        ORDER BY u.unit_id
        """
    )


def _next_code(unit_code: str) -> str:
    suffix = unit_code.split("-", 1)[1] if "-" in unit_code else unit_code
    base = f"{DPS_CODE}-{suffix}"[:32]
    code = base
    n = 2
    while db_manager.query("SELECT 1 FROM unit WHERE unit_code = :c", {"c": code}):
        extra = f"-{n}"
        code = (base[: 32 - len(extra)] + extra)
        n += 1
    return code


def _move_units(dps_id: int) -> None:
    for row in _storage_units():
        new_code = row["unit_code"]
        if not str(row["unit_code"]).startswith(f"{DPS_CODE}-"):
            new_code = _next_code(row["unit_code"])
        db_manager.execute(
            """
            UPDATE unit
            SET plant_id = :p, unit_code = :c, updated_at = now()
            WHERE unit_id = :u
            """,
            {"p": dps_id, "c": new_code, "u": row["unit_id"]},
        )


def _refresh_dps_period(dps_id: int) -> None:
    start = db_manager.query(
        """
        SELECT MIN(per.effective_from) AS start_on
        FROM unit u
        JOIN unit_period per ON per.unit_id = u.unit_id
        WHERE u.plant_id = :id
        """,
        {"id": dps_id},
    )
    start_on = start[0]["start_on"] if start else None
    if not start_on:
        return
    db_manager.execute("DELETE FROM plant_period WHERE plant_id = :id", {"id": dps_id})
    db_manager.execute(
        """
        INSERT INTO plant_period (plant_id, effective_from, effective_to)
        VALUES (:id, :f, NULL)
        """,
        {"id": dps_id, "f": start_on},
    )


def _drop_empty_storage_plants() -> None:
    rows = db_manager.query(
        """
        SELECT p.plant_id, p.plant_code
        FROM plant p
        LEFT JOIN unit u ON u.plant_id = p.plant_id
        WHERE p.plant_code = ANY(string_to_array(:codes, ','))
          AND u.unit_id IS NULL
        """,
        {"codes": ",".join(OLD_CODES)},
    )
    for row in rows:
        db_manager.execute("DELETE FROM plant_period WHERE plant_id = :id", {"id": row["plant_id"]})
        db_manager.execute("DELETE FROM plant WHERE plant_id = :id", {"id": row["plant_id"]})
        db_manager.execute(
            "DELETE FROM gdis_factory_map WHERE plant_code = :c",
            {"c": row["plant_code"]},
        )


def _refresh_dps_factory_map() -> None:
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
        JOIN unit_period up ON up.unit_id = u.unit_id
        JOIN fuel f ON f.fuel_id = up.primary_fuel_id
        WHERE f.fuel_code = 'bess' AND l.factory_id IS NOT NULL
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
    dps_id = _plant_id(DPS_CODE, DPS_NAME)
    _move_units(dps_id)
    _refresh_dps_period(dps_id)
    _refresh_dps_factory_map()
    _drop_empty_storage_plants()
    print("storage units moved to power supply department")


if __name__ == "__main__":
    main()
