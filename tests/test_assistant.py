import asyncio
import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import app
from assistant import help as help_docs
from assistant import llm as llm_mod
from assistant.llm import ChatChunk
from assistant.contract import date_evidence, is_placeholder
from assistant.orchestrator import _clean, _inline_call, _needs_help_tool
from assistant.tools import ToolContext, _pick, _scrub, allowed_tools, run_tool
from config import get_settings
from database.manager import db_manager
from repository import assistant_queries, home, outage_vcs
from repository import auth as auth_repo
from tests.helpers import auth_header, login_ready

client = TestClient(app)


class FakeChat:
    """依序回放每一輪的輸出；每輪是 (文字, 工具呼叫清單)。"""

    model = "fake-model"

    def __init__(self, rounds=None, online=True):
        self.rounds = list(rounds or [])
        self.online = online
        self.seen_tools: list[list[str]] = []
        self.seen_messages: list[list[dict]] = []

    async def stream(self, messages, tools=None, think=None):
        self.seen_tools.append([t["function"]["name"] for t in tools or []])
        self.seen_messages.append(messages)
        text, calls = self.rounds.pop(0) if self.rounds else ("好的。", [])
        for piece in (text[: len(text) // 2], text[len(text) // 2 :]):
            if piece:
                yield ChatChunk(text=piece)
        yield ChatChunk(tool_calls=calls, done=True, prompt_tokens=10, completion_tokens=5)

    async def health(self):
        return {"online": self.online, "model": self.model, "reason": None if self.online else "OLLAMA_DOWN"}

    async def warm(self):
        return None


_created: list[str] = []


@pytest.fixture(autouse=True)
def _drop_test_conversations():
    yield
    while _created:
        db_manager.execute(
            "DELETE FROM assistant_conversation WHERE conversation_id = :id", {"id": _created.pop()}
        )


@pytest.fixture
def fake():
    chat = FakeChat()
    app.dependency_overrides[llm_mod.get_chat_model] = lambda: chat
    yield chat
    app.dependency_overrides.pop(llm_mod.get_chat_model, None)


def _token(account: str) -> dict:
    return auth_header(login_ready(client, account))


_created_2027 = False


def _drop_outage_year(year: int) -> None:
    rows = db_manager.query("SELECT repo_id FROM outage_repo WHERE plan_year = :y", {"y": year})
    if not rows:
        return
    repo_id = rows[0]["repo_id"]
    db_manager.execute("DELETE FROM outage_workspace WHERE repo_id = :r", {"r": repo_id})
    db_manager.execute("DELETE FROM outage_ref WHERE repo_id = :r", {"r": repo_id})
    db_manager.execute("DELETE FROM outage_reflog WHERE repo_id = :r", {"r": repo_id})
    db_manager.execute("DELETE FROM outage_commit WHERE repo_id = :r", {"r": repo_id})
    db_manager.execute("DELETE FROM outage_repo WHERE repo_id = :r", {"r": repo_id})


@pytest.fixture(scope="module", autouse=True)
def _assistant_master():
    """沿用已匯入的台中主檔；若還沒有 2027 年度就暫建，測完只刪這次建立的年度。"""
    global _created_2027
    plant = db_manager.query("SELECT management_id FROM management WHERE management_code = 'TAICHUNG'")
    unit = db_manager.query("SELECT unit_id FROM unit WHERE unit_name = '台中#10'")
    assert plant and unit, "助理測試需要已匯入的台中發電廠與台中#10"
    if not db_manager.query("SELECT 1 FROM outage_repo WHERE plan_year = 2027"):
        admin = _token("admin")
        repo = client.post("/api/v1/power/outage/repos", headers=admin, json={"plan_year": 2027})
        assert repo.status_code == 200, repo.text
        _created_2027 = True
    yield
    if _created_2027:
        _drop_outage_year(2027)
        _created_2027 = False


def _new_conversation(headers: dict) -> str:
    res = client.post("/api/v1/assistant/conversations", json={}, headers=headers)
    assert res.status_code == 200, res.text
    _created.append(res.json()["data"]["conversation_id"])
    return _created[-1]


def _events(body: str) -> list[tuple[str, dict]]:
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def _ask(headers: dict, conversation_id: str, text: str, page_context: dict | None = None):
    body: dict = {"content": text}
    if page_context:
        body["page_context"] = page_context
    return client.post(
        f"/api/v1/assistant/conversations/{conversation_id}/messages",
        json=body,
        headers=headers,
    )


def test_requires_login_and_permission(fake):
    assert client.get("/api/v1/assistant/status").status_code == 401
    headers = _token("data01")
    db_manager.execute(
        """
        DELETE FROM role_permission
        WHERE role_id = (SELECT role_id FROM role WHERE role_code = 'data')
          AND permission_id = (SELECT permission_id FROM permission WHERE permission_name = 'assistant.use')
        """
    )
    try:
        res = client.get("/api/v1/assistant/status", headers=headers)
        assert res.status_code == 403
        assert res.json()["error_code"] == "PERMISSION_DENIED"
    finally:
        db_manager.execute(
            """
            INSERT INTO role_permission (role_id, permission_id)
            SELECT r.role_id, p.permission_id FROM role r, permission p
            WHERE r.role_code = 'data' AND p.permission_name = 'assistant.use'
            ON CONFLICT DO NOTHING
            """
        )


def test_tools_offered_follow_role(fake):
    data = client.get("/api/v1/assistant/status", headers=_token("data01")).json()["data"]
    names = {t["name"] for t in data["tools"]}
    assert data["online"] is True
    assert "search_help" in names
    assert "describe_schema" in names and "run_readonly_sql" in names
    assert not any(
        n.startswith("outage_") or n.startswith("propose_") or n in ("list_users", "list_api_keys", "list_units")
        for n in names
    )

    admin = client.get("/api/v1/assistant/status", headers=_token("admin")).json()["data"]
    assert {"outage_blocks", "list_users", "list_api_keys", "list_units", "propose_unit"} <= {
        t["name"] for t in admin["tools"]
    }
    power = client.get("/api/v1/assistant/status", headers=_token("power01")).json()["data"]
    assert {"propose_management", "propose_unit", "propose_fuel", "propose_outage_block"} <= {t["name"] for t in power["tools"]}


def test_stream_runs_tool_saves_and_audits(fake):
    headers = _token("admin")
    cid = _new_conversation(headers)
    fake.rounds = [
        ("", [{"name": "list_roles", "arguments": {}}]),
        ("目前共有 3 個角色。", []),
    ]
    res = _ask(headers, cid, "系統有哪些角色？")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    events = _events(res.text)
    kinds = [e for e, _ in events]
    assert kinds[0] == "status"
    assert kinds.index("tool") < kinds.index("card") < kinds.index("delta") < kinds.index("done")
    tool = next(d for e, d in events if e == "tool")
    assert tool["name"] == "list_roles" and tool["ok"] and tool["row_count"] >= 3
    done = events[-1][1]
    assert done["content"] == "目前共有 3 個角色。"

    conv = client.get(f"/api/v1/assistant/conversations/{cid}", headers=headers).json()["data"]
    assert conv["title"] == "系統有哪些角色？"
    roles = [m["role"] for m in conv["messages"]]
    assert roles == ["user", "assistant"]
    answer = conv["messages"][1]
    assert answer["tool_trace"][0]["name"] == "list_roles"
    assert answer["model"] == "fake-model"

    audit = db_manager.query(
        """
        SELECT detail FROM audit_logs
        WHERE action = 'assistant_ask' AND target = :t
        ORDER BY created_at DESC
        LIMIT 1
        """,
        {"t": f"assistant:{cid}"},
    )
    assert audit and audit[0]["detail"]["tools"] == ["list_roles"]


def test_forced_call_to_unpermitted_tool_is_refused(fake):
    headers = _token("data01")
    cid = _new_conversation(headers)
    fake.rounds = [("", [{"name": "list_users", "arguments": {}}]), ("查不到。", [])]
    events = _events(_ask(headers, cid, "列出所有帳號").text)
    tool = next(d for e, d in events if e == "tool")
    assert tool["ok"] is False
    assert "admin.users" in tool["error"]
    assert not any(e == "card" for e, _ in events)
    assert "list_users" not in fake.seen_tools[0]


def test_create_unit_without_tool_gets_one_retry(fake):
    headers = _token("power01")
    cid = _new_conversation(headers)
    fake.rounds = [
        ("請按前往填寫，到表單補齊後儲存。", []),
        ("", [{"name": "propose_unit", "arguments": {"action": "create"}}]),
        ("請按前往填寫，到表單補齊後儲存。", []),
    ]
    events = _events(_ask(headers, cid, "幫我新增一台機組").text)
    kinds = [e for e, _ in events]
    assert "reset" in kinds and "proposal" in kinds
    proposal = next(d for e, d in events if e == "proposal")
    assert proposal["form_only"] is True
    assert proposal["kind"] == "unit.create"


def test_ungrounded_numbers_get_one_retry(fake):
    headers = _token("admin")
    cid = _new_conversation(headers)
    fake.rounds = [
        ("共有 5 個帳號。", []),
        ("", [{"name": "list_users", "arguments": {}}]),
        ("依查詢結果回答。", []),
    ]
    events = _events(_ask(headers, cid, "有幾個帳號？").text)
    kinds = [e for e, _ in events]
    assert "reset" in kinds and "tool" in kinds
    assert events[-1][1]["content"] == "依查詢結果回答。"


def test_offline_and_busy_return_envelope(fake):
    headers = _token("admin")
    cid = _new_conversation(headers)
    fake.online = False
    res = _ask(headers, cid, "今天如何？")
    assert res.status_code == 503
    assert res.json()["error_code"] == "ASSISTANT_OFFLINE"
    fake.online = True

    user_id = asyncio.run(auth_repo.aget_me("admin"))["user_id"]
    assert llm_mod.claim_user(user_id)
    try:
        res = _ask(headers, cid, "今天如何？")
        assert res.status_code == 429
        assert res.json()["error_code"] == "ASSISTANT_BUSY"
    finally:
        llm_mod.release_user(user_id)


def test_conversations_are_private(fake):
    admin = _token("admin")
    cid = _new_conversation(admin)
    fake.rounds = [("你好。", [])]
    done = _events(_ask(admin, cid, "嗨").text)[-1][1]

    other = _token("power01")
    assert client.get(f"/api/v1/assistant/conversations/{cid}", headers=other).status_code == 404
    assert client.patch(f"/api/v1/assistant/conversations/{cid}", json={"title": "x"}, headers=other).status_code == 404
    assert client.delete(f"/api/v1/assistant/conversations/{cid}", headers=other).status_code == 404
    assert _ask(other, cid, "偷看").status_code == 404
    fb = f"/api/v1/assistant/messages/{done['message_id']}/feedback"
    assert client.post(fb, json={"score": 1}, headers=other).status_code == 404
    assert cid not in {c["conversation_id"] for c in client.get("/api/v1/assistant/conversations", headers=other).json()["data"]}

    assert client.post(fb, json={"score": -1, "note": "不準"}, headers=admin).status_code == 200
    renamed = client.patch(f"/api/v1/assistant/conversations/{cid}", json={"title": "改名"}, headers=admin).json()["data"]
    assert renamed["title"] == "改名"
    assert client.delete(f"/api/v1/assistant/conversations/{cid}", headers=admin).status_code == 200
    assert client.get(f"/api/v1/assistant/conversations/{cid}", headers=admin).status_code == 404


def test_scrub_and_truncation():
    cleaned = _scrub({"account": "a", "password_hash": "x", "nested": [{"key_hash": "y", "token": "z", "name": "n"}]})
    assert cleaned == {"account": "a", "nested": [{"name": "n"}]}

    settings = get_settings()
    original = settings.ASSISTANT_MAX_ROWS
    object.__setattr__(settings, "ASSISTANT_MAX_ROWS", 2)

    async def go():
        user = await auth_repo.aget_me("admin")
        ctx = ToolContext(user, await home.atoday())
        try:
            return await run_tool("list_fuels", {}, ctx)
        finally:
            await db_manager.adispose()

    try:
        run = asyncio.run(go())
    finally:
        object.__setattr__(settings, "ASSISTANT_MAX_ROWS", original)
    assert run.ok and run.row_count > 2
    assert run.payload["truncated"] is True
    assert len(run.payload["rows"]) == 2 and len(run.card["rows"]) == 2


_WATCHED = (
    "outage_workspace", "outage_commit", "outage_ref", "outage_reflog", "outage_repo",
    "unit", "physical_unit_period", "management", "fuel", '"user"', "role", "role_permission", "api_key",
)


def _counts() -> dict:
    return {t: db_manager.query(f"SELECT count(*) AS n FROM {t}")[0]["n"] for t in _WATCHED}


def test_every_tool_is_read_only():
    from assistant.tools import TOOLS

    years = db_manager.query("SELECT plan_year FROM outage_repo ORDER BY plan_year LIMIT 1")
    year = years[0]["plan_year"] if years else 2027
    args = {
        "search_help": {"query": "合併"},
        "run_readonly_sql": {"sql": "SELECT unit_name FROM assistant_unit"},
        "describe_schema": {},
        "outage_log": {"year": year},
        "outage_commit_detail": {"year": year, "commit": "main"},
        "outage_diff": {"year": year, "a": "main", "b": "main"},
        "outage_refs": {"year": year},
        "outage_blocks": {"year": year},
        "outage_units_for_year": {"year": year},
        "outage_reserve": {"year": year},
        "my_outage_workspace": {"year": year},
        "role_permissions": {"role": "admin"},
    }
    had_workspace = bool(
        db_manager.query(
            """
            SELECT 1 FROM outage_workspace w JOIN outage_repo r ON r.repo_id = w.repo_id
            WHERE r.plan_year = :y AND w.user_id = (SELECT user_id FROM "user" WHERE account = 'power01')
            """,
            {"y": year},
        )
    )
    before = _counts()

    async def go():
        ctx = ToolContext(await auth_repo.aget_me("power01"), await home.atoday())
        ctx.user["permissions"] = sorted(set(ctx.user["permissions"]) | {"admin.users", "admin.api_keys"})
        try:
            return [await run_tool(t.name, args.get(t.name, {}), ctx) for t in TOOLS if not t.name.startswith("propose_")]
        finally:
            await db_manager.adispose()

    runs = asyncio.run(go())
    assert all(r.ok for r in runs), [r.payload for r in runs if not r.ok]
    assert _counts() == before
    ws = next(r for r in runs if r.name == "my_outage_workspace")
    assert ws.payload["opened"] is had_workspace


def test_help_respects_permissions():
    data_hits = help_docs.search("怎麼合併分支到 main", {"data.view"})
    assert all(h["path"] in (None, "") or not h["path"].startswith("/power") for h in data_hits)
    power_hits = help_docs.search("怎麼合併分支到 main", {"power.outage.view"})
    assert power_hits and power_hits[0]["title"] == "建立分支與合併"


def test_inline_call_and_clean():
    names = {"search_help", "list_units"}
    assert _inline_call('search_help\n{"query": "合併"}', names) == [{"name": "search_help", "arguments": {"query": "合併"}}]
    assert _inline_call('{"name": "list_units", "arguments": {"fuel": "燃煤"}}', names)[0]["name"] == "list_units"
    assert _inline_call('{"name": "drop_db", "arguments": {}}', names) == []
    assert _inline_call("今天沒有大修。", names) == []

    text = "結果如下\n```json\n{\"fake\": 1}\n```\n請看 [排程](/power/outage?year=2027) 或 [假頁](/evil)。"
    out = _clean(text, {"/power/outage?year=2027"})
    assert "fake" not in out
    assert "[排程](/power/outage?year=2027)" in out
    assert "[假頁]" not in out and "假頁" in out


def test_propose_tools_are_read_only_and_validated():
    before = _counts()
    plant_n = db_manager.query("SELECT count(*) AS n FROM management")[0]["n"]

    async def go():
        power = ToolContext(await auth_repo.aget_me("power01"), await home.atoday())
        data = ToolContext(await auth_repo.aget_me("data01"), await home.atoday())
        admin = ToolContext(await auth_repo.aget_me("admin"), await home.atoday())
        try:
            denied = await run_tool("propose_unit", {"action": "create"}, data)
            missing = await run_tool("propose_unit", {"action": "create", "plant": "台中發電廠"}, power)
            plant_draft = await run_tool("propose_management", {"action": "create"}, power)
            created = await run_tool(
                "propose_unit",
                {
                    "action": "create",
                    "plant": "台中發電廠",
                    "unit_code": "TC-ASSIST",
                    "unit_name": "助理測試機組",
                    "primary_fuel": "燃煤",
                    "capacity_mw": 100,
                },
                power,
            )
            unknown = await run_tool(
                "propose_unit",
                {"action": "update", "unit": "不存在的機組", "unit_name": "x"},
                power,
            )
            draft = await assistant_queries.aworkspace_draft(2027, admin.user["user_id"])
            tc1 = next(u for u in await outage_vcs.aunits_for_year(2027) if u["unit_name"] == "台中#10")
            taken = [(b["start"], b["end"]) for b in draft["blocks"] if b["unit_id"] == tc1["unit_id"]]
            start = next(
                d
                for d in (date(2027, 1, 4) + timedelta(days=14 * i) for i in range(25))
                if all(not (d.isoformat() < e and s < (d + timedelta(days=9)).isoformat()) for s, e in taken)
            )
            block = await run_tool(
                "propose_outage_block",
                {
                    "year": 2027,
                    "action": "add",
                    "unit": "台中#10",
                    "start": start.isoformat(),
                    "end": (start + timedelta(days=9)).isoformat(),
                },
                admin,
            )
            return denied, missing, plant_draft, created, unknown, block, draft["branch"]
        finally:
            await db_manager.adispose()

    denied, missing, plant_draft, created, unknown, block, branch = asyncio.run(go())
    assert denied.ok is False and "權限" in denied.payload["message"]
    assert missing.ok and missing.proposal and missing.proposal["form_only"] is True
    assert missing.proposal["form"]["dialog"] == "unit"
    assert missing.proposal["body"]["unit_code"] == ""
    assert plant_draft.ok and plant_draft.proposal and plant_draft.proposal["form_only"] is True
    assert plant_draft.proposal["form"]["dialog"] == "plant"
    assert created.ok and created.proposal and created.proposal["endpoint"] == "/power/units"
    assert created.proposal["form_only"] is True
    assert created.proposal["status"] == "pending"
    assert unknown.ok is False
    assert block.ok and block.proposal["kind"] == "outage.block"
    assert block.proposal["form"]["branch"] == branch
    assert _counts() == before
    assert db_manager.query("SELECT count(*) AS n FROM management")[0]["n"] == plant_n
    assert not db_manager.query("SELECT 1 FROM unit WHERE unit_code = 'TC-ASSIST'")


def test_proposal_stream_result_is_owner_only(fake):
    headers = _token("power01")
    cid = _new_conversation(headers)
    fake.rounds = [
        (
            "",
            [
                {
                    "name": "propose_unit",
                    "arguments": {
                        "action": "create",
                        "plant": "台中發電廠",
                        "unit_code": "TC-ASSIST2",
                        "unit_name": "助理測試機組二",
                        "primary_fuel": "燃煤",
                        "capacity_mw": 80,
                    },
                }
            ],
        ),
        ("請按前往填寫，到表單補齊後儲存。", []),
    ]
    events = _events(
        _ask(headers, cid, "幫我新增一台機組", {"path": "/power/units"}).text
    )
    kinds = [e for e, _ in events]
    assert "proposal" in kinds
    proposal = next(d for e, d in events if e == "proposal")
    done = events[-1][1]
    assert done["proposals"][0]["proposal_id"] == proposal["proposal_id"]
    assert "目前畫面" in fake.seen_messages[0][0]["content"]
    assert not db_manager.query("SELECT 1 FROM unit WHERE unit_code = 'TC-ASSIST2'")

    other = _token("admin")
    url = f"/api/v1/assistant/messages/{done['message_id']}/proposals/{proposal['proposal_id']}/result"
    assert client.post(url, json={"status": "cancelled"}, headers=other).status_code == 404
    res = client.post(url, json={"status": "cancelled", "message": "先不要"}, headers=headers)
    assert res.status_code == 200
    assert res.json()["data"]["status"] == "cancelled"
    audit = db_manager.query(
        "SELECT detail FROM audit_logs WHERE action = 'assistant_proposal' AND target = :t",
        {"t": f"assistant:{done['message_id']}"},
    )
    assert audit and audit[0]["detail"]["status"] == "cancelled"
    again = client.post(url, json={"status": "applied"}, headers=headers)
    assert again.status_code == 409


def test_fail_payload_and_pick_report_incomplete_options():
    items = [{"unit_name": f"機組{i}", "unit_code": f"U{i}"} for i in range(12)]
    try:
        _pick(items, "沒有這台", ("unit_code", "unit_name"), "機組")
        raise AssertionError("should fail")
    except Exception as exc:
        assert exc.code == "NOT_FOUND"
        assert exc.total == 12
        assert exc.options and len(exc.options) == 10
        assert "清單不完整" in exc.message
    assert is_placeholder("YYYY-MM-DD")
    assert is_placeholder("機組名稱或代碼")
    dates, month_days, has_day = date_evidence(("2027 年 11 月 1 日到 11 月 10 日",))
    assert has_day
    assert (11, 1) in month_days and (11, 10) in month_days
    assert any(d.isoformat() == "2027-11-01" for d in dates)


def test_preview_guards_and_form_placeholders():
    async def go():
        admin_user = await auth_repo.aget_me("admin")
        power_user = await auth_repo.aget_me("power01")
        today = await home.atoday()
        admin = ToolContext(admin_user, today)
        grounded = ToolContext(
            admin_user,
            today,
            user_texts=("我想在2027年的主分支新增一台檢修", "大觀"),
        )
        dated = ToolContext(
            admin_user,
            today,
            user_texts=("把台中#10 在 2027 年 11 月 1 日到 11 月 10 日排大修。",),
        )
        power = ToolContext(power_user, today)
        try:
            placeholder = await run_tool(
                "propose_outage_block",
                {"year": 2027, "action": "add", "unit": "機組名稱或代碼", "start": "YYYY-MM-DD", "end": "YYYY-MM-DD"},
                admin,
            )
            guessed = await run_tool(
                "propose_outage_block",
                {"year": 2027, "action": "add", "unit": "大觀", "start": "2027-01-01", "end": "2027-02-01"},
                grounded,
            )
            missing_year = await run_tool("outage_blocks", {"year": 2099}, admin)
            draft = await run_tool(
                "propose_unit",
                {
                    "action": "create",
                    "unit_code": "機組代碼（英數、底線、連字號、#、&）；新增時有講才填，沒講就留空",
                    "unit_name": "機組名稱；新增時有講才填，沒講就留空",
                },
                power,
            )
            ws = await assistant_queries.aworkspace_draft(2027, admin_user["user_id"])
            refs = await outage_vcs.alist_refs(2027)
            other = next((b["name"] for b in refs["branches"] if b["name"] != ws["branch"]), None)
            mismatch = None
            if other:
                mismatch = await run_tool(
                    "propose_outage_block",
                    {
                        "year": 2027,
                        "action": "add",
                        "unit": "台中#10",
                        "start": "2027-11-01",
                        "end": "2027-11-11",
                        "branch": other,
                    },
                    dated,
                )
            return placeholder, guessed, missing_year, draft, mismatch, ws["branch"], other
        finally:
            await db_manager.adispose()

    placeholder, guessed, missing_year, draft, mismatch, branch, other = asyncio.run(go())
    assert placeholder.ok is False
    assert placeholder.payload["next"] == "ask_user"
    assert placeholder.payload.get("missing")
    assert guessed.ok is False
    assert guessed.payload["error"] == "UNGROUNDED"
    assert "起日" in guessed.payload["missing"]
    assert missing_year.ok is False
    assert missing_year.payload["next"] == "search_help"
    assert missing_year.payload.get("options")
    assert draft.ok and draft.proposal["form_only"] is True
    assert draft.proposal["body"]["unit_code"] == ""
    assert draft.proposal["body"]["unit_name"] == ""
    if other:
        assert mismatch.ok is False
        assert mismatch.payload["error"] == "BRANCH_MISMATCH"
        assert mismatch.payload["next"] == "open_page"
        assert branch in mismatch.payload["message"]


def test_help_nudge_for_unsupported_write_and_short_yes(fake):
    headers = _token("admin")
    cid = _new_conversation(headers)
    fake.rounds = [
        ("是否要現在建立？", []),
        ("", [{"name": "search_help", "arguments": {"query": "建立年度"}}]),
        ("請到排程作業頁按「建立年度」。", []),
    ]
    events = _events(_ask(headers, cid, "我想要建立2031年的大修排程。").text)
    kinds = [e for e, _ in events]
    assert "reset" in kinds
    assert any(e == "tool" and d["name"] == "search_help" for e, d in events)

    fake.rounds = [
        ("是否要現在建立？", []),
        ("", [{"name": "search_help", "arguments": {"query": "建立年度"}}]),
        ("請到排程作業頁按「建立年度」。", []),
    ]
    events = _events(_ask(headers, cid, "是").text)
    assert any(e == "tool" and d["name"] == "search_help" for e, d in events)

    tools = allowed_tools({"power.outage.view", "power.outage.edit"})
    assert _needs_help_tool("是", ("我想要建立2031年的大修排程。", "是"), [], tools)
    assert not _needs_help_tool("我想在2027年新增一台檢修", ("我想在2027年新增一台檢修",), [], tools)
    assert not _needs_help_tool("已經建立哪些大修排程年度？", ("已經建立哪些大修排程年度？",), [], tools)
