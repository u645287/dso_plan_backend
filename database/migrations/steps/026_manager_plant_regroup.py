"""既有風力、光電、地熱、水力機組改掛管理單位。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402
from repository.gdis_catalog import PLANT_GROUPS, resolve_manager  # noqa: E402

MANAGER_CODES = (
    "DRE",
    "GUISHAN",
    "SHIMEN",
    "ZHUOLAN",
    "DAJIA",
    "WANDA",
    "DAGUAN",
    "MINGTAN",
    "GAOPING",
    "LANYANG",
    "EAST",
)


def _ensure_managers() -> dict[str, str]:
    names = {code: name for code, name, _patterns in PLANT_GROUPS}
    ids: dict[str, str] = {}
    for code in MANAGER_CODES:
        if code not in names:
            continue
        existing = db_manager.query(
            "SELECT plant_id FROM plant WHERE plant_code = :c",
            {"c": code},
        )
        if existing:
            plant_id = existing[0]["plant_id"]
            db_manager.execute(
                "UPDATE plant SET plant_name = :n, ownership = 'own', updated_at = now() WHERE plant_id = :id",
                {"n": names[code], "id": plant_id},
            )
        else:
            row = db_manager.execute_returning(
                """
                INSERT INTO plant (plant_code, plant_name, ownership, sort_order)
                VALUES (:c, :n, 'own', 0)
                RETURNING plant_id
                """,
                {"c": code, "n": names[code]},
            )
            plant_id = row["plant_id"]
        ids[code] = str(plant_id)
    return ids


def _regroup_units(manager_ids: dict[str, str]) -> None:
    rows = db_manager.query(
        """
        SELECT u.unit_id, u.unit_name, p.plant_code, p.plant_name, f.fuel_code
        FROM unit u
        JOIN plant p ON p.plant_id = u.plant_id
        JOIN fuel f ON f.fuel_id = u.primary_fuel_id
        """
    )
    for row in rows:
        plant = {
            "plant_code": row["plant_code"],
            "plant_name": row["plant_name"],
        }
        resolved = resolve_manager(plant, row["fuel_code"], row["unit_name"], row["plant_name"])
        target = resolved["plant_code"]
        if target == row["plant_code"]:
            continue
        plant_id = manager_ids.get(target)
        if not plant_id:
            found = db_manager.query(
                "SELECT plant_id FROM plant WHERE plant_code = :c",
                {"c": target},
            )
            if not found:
                continue
            plant_id = str(found[0]["plant_id"])
        db_manager.execute(
            "UPDATE unit SET plant_id = :p, updated_at = now() WHERE unit_id = :u",
            {"p": plant_id, "u": row["unit_id"]},
        )


def _refresh_manager_periods() -> None:
    for code in MANAGER_CODES:
        plant = db_manager.query(
            "SELECT plant_id FROM plant WHERE plant_code = :c",
            {"c": code},
        )
        if not plant:
            continue
        plant_id = plant[0]["plant_id"]
        start = db_manager.query(
            """
            SELECT MIN(per.effective_from) AS start_on
            FROM unit u
            JOIN unit_period per ON per.unit_id = u.unit_id
            WHERE u.plant_id = :id
            """,
            {"id": plant_id},
        )
        start_on = start[0]["start_on"] if start else None
        if not start_on:
            continue
        db_manager.execute("DELETE FROM plant_period WHERE plant_id = :id", {"id": plant_id})
        db_manager.execute(
            """
            INSERT INTO plant_period (plant_id, effective_from, effective_to)
            VALUES (:id, :f, NULL)
            """,
            {"id": plant_id, "f": start_on},
        )


def _drop_empty_plants() -> None:
    empty = db_manager.query(
        """
        SELECT p.plant_id
        FROM plant p
        LEFT JOIN unit u ON u.plant_id = p.plant_id
        WHERE u.unit_id IS NULL
        """
    )
    for row in empty:
        db_manager.execute("DELETE FROM plant_period WHERE plant_id = :id", {"id": row["plant_id"]})
        db_manager.execute("DELETE FROM plant WHERE plant_id = :id", {"id": row["plant_id"]})


def _refresh_factory_map() -> None:
    db_manager.execute(
        """
        DELETE FROM gdis_factory_map
        WHERE plant_code NOT IN (SELECT plant_code FROM plant)
        """
    )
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
        WHERE l.factory_id IS NOT NULL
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
    manager_ids = _ensure_managers()
    _regroup_units(manager_ids)
    _refresh_manager_periods()
    _drop_empty_plants()
    _refresh_factory_map()
    print("renewable and hydro units regrouped to managing plants")


if __name__ == "__main__":
    main()
