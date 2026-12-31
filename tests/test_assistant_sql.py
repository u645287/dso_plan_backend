import asyncio

import pytest

from assistant.schema_catalog import view_names
from assistant.sql_guard import SqlGuardError, check
from assistant.tools import ToolContext, run_tool
from database.manager import db_manager
from repository import assistant_sql, auth as auth_repo, home


ADMIN = {
    "power.unit.manage",
    "power.outage.view",
    "admin.users",
    "admin.api_keys",
}


def test_guard_allows_select_on_permitted_view():
    guarded = check(
        "SELECT unit_name, management_name FROM assistant_unit WHERE primary_fuel_name LIKE '%燃煤%'",
        view_names(ADMIN),
        limit=50,
    )
    assert "assistant_unit" in guarded.views
    assert guarded.sql.lower().startswith("select * from (")
    assert "limit 50" in guarded.sql.lower()


def test_guard_rejects_write_and_base_table():
    allowed = view_names(ADMIN)
    with pytest.raises(SqlGuardError) as write:
        check("DELETE FROM assistant_unit", allowed, limit=10)
    assert write.value.code == "SQL_FORBIDDEN"
    with pytest.raises(SqlGuardError) as table:
        check("SELECT unit_name FROM unit", allowed, limit=10)
    assert table.value.code == "SQL_FORBIDDEN"
    with pytest.raises(SqlGuardError) as multi:
        check("SELECT unit_name FROM assistant_unit; SELECT 1", allowed, limit=10)
    assert multi.value.code == "SQL_FORBIDDEN"


def test_guard_rejects_unauthorized_view_and_secrets():
    power = view_names({"power.unit.manage"})
    with pytest.raises(SqlGuardError) as denied:
        check("SELECT account FROM assistant_user", power, limit=10)
    assert denied.value.code == "SQL_DENIED"
    with pytest.raises(SqlGuardError):
        check('SELECT password_hash FROM assistant_user', view_names(ADMIN), limit=10)
    with pytest.raises(SqlGuardError):
        check("SELECT * FROM refresh_token", view_names(ADMIN), limit=10)


def test_guard_allows_with_and_time_literal():
    guarded = check(
        "WITH coal AS (SELECT unit_name FROM assistant_unit WHERE status = 'commercial') SELECT * FROM coal",
        view_names({"power.unit.manage"}),
        limit=20,
    )
    assert "assistant_unit" in guarded.views
    timed = check(
        "SELECT created_at FROM assistant_outage_commit WHERE created_at >= '2026-01-01 00:00:00'",
        view_names({"power.outage.view"}),
        limit=5,
    )
    assert "assistant_outage_commit" in timed.views


def test_readonly_sql_runs_and_hides_other_roles():
    async def go():
        admin = await auth_repo.aget_me("admin")
        data = await auth_repo.aget_me("data01")
        today = await home.atoday()
        try:
            ok = await run_tool(
                "run_readonly_sql",
                {"sql": "SELECT fuel_name FROM assistant_fuel ORDER BY fuel_name"},
                ToolContext(admin, today),
            )
            denied = await run_tool(
                "run_readonly_sql",
                {"sql": "SELECT unit_name FROM assistant_unit"},
                ToolContext(data, today),
            )
            schema = await run_tool("describe_schema", {}, ToolContext(admin, today))
            return ok, denied, schema
        finally:
            await db_manager.adispose()

    ok, denied, schema = asyncio.run(go())
    assert ok.ok, ok.payload
    assert ok.payload["row_count"] >= 1
    assert denied.ok is False
    assert schema.ok and schema.payload["view_count"] >= 8
    names = {v["name"] for v in schema.payload["views"]}
    assert "assistant_unit" in names
    assert "assistant_physical_unit" in names
    assert "assistant_gdis_factory_map" not in names
    assert "assistant_user" in names


def test_describe_schema_filters_permissions():
    views = assistant_sql.describe_for({"power.outage.view"})
    names = {v["name"] for v in views}
    assert "assistant_outage_block" in names
    assert "assistant_unit" not in names
    assert "assistant_user" not in names
