"""機組代碼改為 GDIS UNIT_NUMBER，不加電廠英文前綴。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def _pick_number(rows: list[dict]) -> str | None:
    bodies = [r for r in rows if r["link_role"] in ("B", "C")]
    for row in bodies:
        name = row["gdis_name"] or ""
        if "GT#" in name and row["unit_number"]:
            return str(row["unit_number"]).strip()
    gen = next((r for r in bodies if r["link_role"] == "B" and r["unit_number"]), None)
    src = gen or next((r for r in bodies if r["unit_number"]), None)
    if not src:
        return None
    return str(src["unit_number"]).strip()


def main() -> None:
    units = db_manager.query("SELECT unit_id, unit_code FROM unit ORDER BY unit_id")
    links = db_manager.query(
        """
        SELECT unit_id, link_role, unit_number, unit_name AS gdis_name
        FROM gdis_unit_link
        WHERE unit_id IS NOT NULL
        ORDER BY unit_id, gdis_unit_id
        """
    )
    by_unit: dict[int, list[dict]] = {}
    for row in links:
        by_unit.setdefault(row["unit_id"], []).append(row)

    planned: list[tuple[int, str]] = []
    used: set[str] = set()
    for unit in units:
        number = _pick_number(by_unit.get(unit["unit_id"], []))
        if not number:
            continue
        code = number
        n = 2
        while code in used:
            suffix = f"-{n}"
            code = (number[: 32 - len(suffix)] + suffix)
            n += 1
        used.add(code)
        planned.append((unit["unit_id"], code))

    for unit_id, _code in planned:
        db_manager.execute(
            "UPDATE unit SET unit_code = :c, updated_at = now() WHERE unit_id = :id",
            {"c": f"tmp-{unit_id}", "id": unit_id},
        )
    for unit_id, code in planned:
        db_manager.execute(
            "UPDATE unit SET unit_code = :c, updated_at = now() WHERE unit_id = :id",
            {"c": code, "id": unit_id},
        )
    print("unit codes rewritten to GDIS unit numbers")


if __name__ == "__main__":
    main()
