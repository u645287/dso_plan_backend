from database.manager import db_manager
from database.migrations.manifest import MIGRATIONS


def test_manifest_ids_unique_and_sorted():
    ids = [m.id for m in MIGRATIONS]
    assert ids == sorted(ids)
    assert len(ids) == len(set(ids))
    for step in MIGRATIONS:
        assert step.path.is_file()


def test_schema_migrations_records_all_steps():
    rows = db_manager.query("SELECT id FROM schema_migrations ORDER BY id")
    applied = {r["id"] for r in rows}
    expected = {m.id for m in MIGRATIONS}
    assert expected.issubset(applied)
