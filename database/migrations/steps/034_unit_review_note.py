"""機組待確認理由。既有待確認機組從最近一次已寫入的 GDIS 預覽補回原因。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def _note(reasons) -> str | None:
    texts = [str(item).strip() for item in (reasons or []) if str(item).strip()]
    if not texts:
        return None
    return "、".join(texts)[:500]


def main() -> None:
    db_manager.execute("ALTER TABLE unit ADD COLUMN IF NOT EXISTS review_note VARCHAR(500)")
    batches = db_manager.query(
        """
        SELECT payload
        FROM gdis_import_batch
        WHERE status = 'committed'
        ORDER BY batch_id DESC
        LIMIT 1
        """
    )
    if batches:
        payload = batches[0]["payload"] or {}
        links = db_manager.query(
            "SELECT unit_id, gdis_unit_id FROM gdis_unit_link WHERE unit_id IS NOT NULL"
        )
        by_gid = {row["gdis_unit_id"]: row["unit_id"] for row in links}
        pending = {
            row["unit_id"]
            for row in db_manager.query("SELECT unit_id FROM unit WHERE review_pending")
        }
        filled = 0
        for unit in payload.get("units") or []:
            note = _note(unit.get("review_reasons"))
            if not note:
                continue
            unit_id = next(
                (by_gid[gid] for gid in (unit.get("gdis_unit_ids") or []) if gid in by_gid),
                None,
            )
            if unit_id not in pending:
                continue
            db_manager.execute(
                """
                UPDATE unit
                SET review_note = :n, updated_at = now()
                WHERE unit_id = :id AND review_pending AND (review_note IS NULL OR btrim(review_note) = '')
                """,
                {"n": note, "id": unit_id},
            )
            filled += 1
        print(f"review notes filled {filled}")
    missing = db_manager.query(
        """
        SELECT count(*) AS n
        FROM unit
        WHERE review_pending AND (review_note IS NULL OR btrim(review_note) = '')
        """
    )[0]["n"]
    print(f"pending without note {missing}")
    print("unit review_note ready")


if __name__ == "__main__":
    main()
