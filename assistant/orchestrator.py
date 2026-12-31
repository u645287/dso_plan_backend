"""一次提問的流程：組提示 → 工具迴圈（邊串流邊執行）→ 存訊息 → 寫稽核。以事件序列回傳給 SSE。"""
from __future__ import annotations

import json
import re
import time
from typing import AsyncIterator, Optional

from assistant.llm import ChatModel, gate, needs_deep_think
from assistant.prompts import system_prompt
from assistant.tools import Tool, ToolContext, allowed_tools, run_tool, tools_for_question
from config import get_settings
from logsetting.log_utils import log_error
from repository import assistant as repo
from repository import audit as audit_repo
from repository import home

Event = tuple[str, dict]
EMPTY_ANSWER = "抱歉，這次沒有產生回答，請換個說法再問一次。"
UNGROUNDED_ANSWER = "這次沒有查到可核對的資料，請再問一次。"
NUDGE = "你剛才沒有呼叫任何工具就給出了資料。請立刻呼叫最合適的工具取得資料再回答；不要道歉，也不要沿用上一題的數字或名稱。若真的沒有工具可查，就直接說查不到，不要編造。"
FORM_NUDGE = "若對應工具會準備預設表單，請立刻呼叫該工具，只帶使用者已經說出的欄位，沒說的留空。不要追問細目，也不要在沒有工具結果時說已準備表單或請使用者前往填寫。"
HELP_NUDGE = "這項寫入不在助理可預覽的範圍。請先呼叫 search_help 查操作步驟，再依說明告訴使用者到哪個頁面、按哪個按鈕。不要假裝代做，也不要重複詢問是否要現在建立。"
SQL_NUDGE = "剛才的 SQL 沒有成功。請先呼叫 describe_schema 看可查檢視，再重寫一句只查那些檢視的 SELECT，然後呼叫 run_readonly_sql。不要查實體表，也不要編造結果。"
_HELPISH = re.compile(r"怎麼|如何|怎樣|要去哪|在哪裡|步驟|可以做什麼")
_FORM_ASK = re.compile(r"新增|建立|加一?[座台個筆]")
_FORM_CLAIM = re.compile(r"前往填寫|預設表單")
_SHORT_AFFIRM = re.compile(r"^(是|對|對的|好|好的|要|嗯|可以|麻煩你|請幫我)([。.!！]*)$")
_UNCOVERED_WRITE = re.compile(
    r"建立\s*(?:20\d{2}\s*年|新?年度)|(?:我要|我想|幫我|請).{0,8}建立.{0,12}(?:年|年度|大修排程)|"
    r"(?:幫我|請|直接|我要|我想|並).{0,16}commit|合併到|合併進|"
    r"切(?:換)?分支|開?新分支|捨棄變更|"
    r"刪除(?:管理單位|電廠|機組|燃料|帳號)|新增帳號|(?:新增|撤銷).{0,6}API\s*KEY",
    re.I,
)
_PREVIEW_BLOCK = re.compile(r"方塊|檢修")

_DIGITS = re.compile(r"\d")
_DATA_ASK = re.compile(r"幾個|幾座|幾台|幾部|多少|列出|名稱|哪些|呢")
_FENCE = re.compile(r"```[a-zA-Z]*\n.*?```", re.S)
_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_TRACE_ECHO = re.compile(r"\n?\[查詢依據\][\s\S]*$")
_MODEL_TAG = re.compile(r"</?channel[^>]*>|<\|/?[A-Za-z0-9_]+\|>", re.I)


def _looks_ungrounded(content: str) -> bool:
    return "```" in content or bool(_DIGITS.search(content))


def _needs_fresh_lookup(question: str, content: str) -> bool:
    if not (content or "").strip():
        return bool(_DATA_ASK.search(question or ""))
    return _looks_ungrounded(content) or bool(_DATA_ASK.search(question or ""))


def _forced_tool(question: str, tools: list[Tool]) -> Optional[tuple[str, dict]]:
    if _HELPISH.search(question or ""):
        return None
    names = {t.name for t in tools}
    text = question or ""
    if "list_management_units" in names and "購電" in text:
        return "list_management_units", {"scope": "purchase"}
    if "list_management_units" in names and "總管理處" in text:
        return "list_management_units", {"scope": "office"}
    if "list_management_units" in names and "管理單位" in text:
        return "list_management_units", {"scope": "all"}
    if "list_management_units" in names and re.search(r"國營|自有", text):
        return "list_management_units", {"ownership": "own", "scope": "plant"}
    if "list_management_units" in names and re.search(r"民營|IPP", text, re.I):
        return "list_management_units", {"ownership": "ipp", "scope": "plant"}
    if "list_units" in names and "機組" in text:
        return "list_units", {}
    if "list_management_units" in names and "電廠" in text:
        return "list_management_units", {"scope": "plant"}
    return None


def _trace_note(traces: list) -> str:
    if isinstance(traces, str):
        try:
            traces = json.loads(traces)
        except json.JSONDecodeError:
            return ""
    bits: list[str] = []
    for item in traces or []:
        if not isinstance(item, dict):
            continue
        title = item.get("title") or item.get("name") or "查詢"
        if not item.get("ok"):
            bits.append(f"{title}失敗")
            continue
        if item.get("row_count") is not None:
            bits.append(f"{title} {item['row_count']} 筆")
        else:
            bits.append(title)
    return ("[查詢依據] " + "；".join(bits)) if bits else ""


def _needs_form_tool(
    question: str,
    content: str,
    traces: list[dict],
    proposals: list[dict],
    tools: list[Tool],
) -> bool:
    if any(p.get("form_only") for p in proposals):
        return False
    draft_tools = [t for t in tools if t.form_draft]
    if not draft_tools:
        return False
    if _FORM_CLAIM.search(content or ""):
        return True
    if _HELPISH.search(question) or not _FORM_ASK.search(question):
        return False
    called = {t["name"] for t in traces}
    return any(t.name not in called and any(subject in question for subject in t.form_subjects) for t in draft_tools)


def _intent_text(question: str, user_texts: tuple[str, ...]) -> str:
    text = (question or "").strip()
    if _SHORT_AFFIRM.match(text) and len(user_texts) >= 2:
        return f"{user_texts[-2]} {text}"
    return text


def _needs_help_tool(
    question: str,
    user_texts: tuple[str, ...],
    traces: list[dict],
    tools: list[Tool],
) -> bool:
    if any(t.get("name") == "search_help" for t in traces):
        return False
    intent = _intent_text(question, user_texts)
    if _HELPISH.search(question) and not _SHORT_AFFIRM.match((question or "").strip()):
        return False
    draft_subjects = tuple(subject for t in tools if t.form_draft for subject in t.form_subjects)
    if _FORM_ASK.search(intent) and any(subject in intent for subject in draft_subjects):
        return False
    if "燃料" in intent and re.search(r"新增|修改", intent) and "刪除" not in intent:
        return False
    if _PREVIEW_BLOCK.search(intent) and not _UNCOVERED_WRITE.search(intent):
        return False
    return bool(_UNCOVERED_WRITE.search(intent))


def _clean(content: str, links: set[str]) -> str:
    """去掉模型自己寫的 JSON 區塊與不是工具回傳的連結，避免假資料或假網址出現在畫面上。"""
    text = _FENCE.sub("", content)
    text = _MD_LINK.sub(lambda m: m.group(0) if m.group(2) in links else m.group(1), text)
    text = _TRACE_ECHO.sub("", text)
    text = _MODEL_TAG.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_INLINE = re.compile(r"^(?:<tool_call>\s*)?([A-Za-z_]+)?\s*(\{.*\})\s*(?:</tool_call>)?$", re.S)


def _inline_call(content: str, names: set[str]) -> list[dict]:
    """有些小模型把工具呼叫寫成內文（JSON，或「工具名 + 參數 JSON」），這裡接回來。"""
    text = content.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    m = _INLINE.match(text)
    if not m:
        return []
    try:
        obj = json.loads(m.group(2))
    except json.JSONDecodeError:
        return []
    if not isinstance(obj, dict):
        return []
    if m.group(1):
        name, args = m.group(1), obj
    else:
        name, args = obj.get("name"), obj.get("arguments") or obj.get("parameters") or {}
    if name in names and isinstance(args, dict):
        return [{"name": name, "arguments": args}]
    return []


def _page_context(raw: Optional[dict]) -> dict:
    if not raw:
        return {}
    path = str(raw.get("path") or "")
    out: dict = {}
    if path.startswith("/") and ".." not in path and len(path) <= 200:
        out["path"] = path
    year = raw.get("year")
    if isinstance(year, int) and 2000 <= year <= 2100:
        out["year"] = year
    branch = raw.get("branch")
    if isinstance(branch, str) and branch.strip():
        out["branch"] = branch.strip()[:64]
    unit_id = raw.get("unit_id")
    if isinstance(unit_id, int) and unit_id >= 1:
        out["unit_id"] = unit_id
    elif isinstance(unit_id, str) and unit_id.isdigit() and int(unit_id) >= 1:
        out["unit_id"] = int(unit_id)
    return out


async def answer(
    user: dict,
    conversation_id: str,
    question: str,
    llm: ChatModel,
    ip: str = "",
    page_context: Optional[dict] = None,
) -> AsyncIterator[Event]:
    settings = get_settings()
    started = time.perf_counter()
    history = []
    for m in await repo.arecent_history(conversation_id, settings.ASSISTANT_HISTORY_TURNS):
        if m.get("role") not in ("user", "assistant") or not m.get("content"):
            continue
        content = m["content"]
        note = _trace_note(m.get("tool_trace") or []) if m.get("role") == "assistant" else ""
        history.append({"role": m["role"], "content": f"{content}\n{note}" if note else content})
    user_texts = tuple(m["content"] for m in history if m.get("role") == "user" and m.get("content")) + (question,)
    ctx = ToolContext(user=user, today=await home.atoday(), user_texts=user_texts)
    tools = tools_for_question(question, ctx.permissions)
    schemas = [t.schema() for t in tools]
    names = {t.name for t in tools} | {t.name for t in allowed_tools(ctx.permissions)}
    page = _page_context(page_context)

    await repo.aadd_message(conversation_id, "user", question)
    messages: list[dict] = [
        {"role": "system", "content": system_prompt(user, ctx.today, [t.title for t in tools], page)},
        *history,
        {"role": "user", "content": question},
    ]

    traces: list[dict] = []
    proposals: list[dict] = []
    final = ""
    rounds = 0
    nudged = False
    forced_used = False
    nudged_form = False
    nudged_help = False
    nudged_sql = False
    prompt_tokens = completion_tokens = 0
    error: str | None = None

    lock = gate()
    if lock.locked():
        yield "status", {"text": "排隊中"}
    async with lock:
        yield "status", {"text": "判斷問題中"}
        yield "status", {"text": "思考中"}
        try:
            for rounds in range(1, settings.ASSISTANT_MAX_TOOL_ROUNDS + 2):
                offer_tools = rounds <= settings.ASSISTANT_MAX_TOOL_ROUNDS
                parts: list[str] = []
                think_parts: list[str] = []
                calls: list[dict] = []
                forced_think = bool(getattr(llm, "think", False))
                use_think = True if forced_think else needs_deep_think(question, traces)
                if use_think:
                    yield "status", {"text": "深度思考中"}
                async for chunk in llm.stream(messages, schemas if offer_tools else None, think=use_think):
                    if chunk.thinking:
                        think_parts.append(chunk.thinking)
                    if chunk.text:
                        parts.append(chunk.text)
                    calls.extend(chunk.tool_calls)
                    if chunk.done:
                        prompt_tokens += chunk.prompt_tokens
                        completion_tokens += chunk.completion_tokens
                content = "".join(parts)
                thinking = "".join(think_parts)
                if offer_tools and not calls:
                    calls = _inline_call(content, names)
                if offer_tools and not calls and not nudged_form and _needs_form_tool(question, content, traces, proposals, tools):
                    nudged_form = True
                    yield "reset", {}
                    yield "status", {"text": "準備表單中"}
                    nudge_msg = {"role": "assistant", "content": content}
                    if thinking:
                        nudge_msg["thinking"] = thinking
                    messages += [nudge_msg, {"role": "user", "content": FORM_NUDGE}]
                    continue
                if offer_tools and not calls and not nudged_help and _needs_help_tool(question, user_texts, traces, tools):
                    nudged_help = True
                    yield "reset", {}
                    yield "status", {"text": "查操作說明中"}
                    nudge_msg = {"role": "assistant", "content": content}
                    if thinking:
                        nudge_msg["thinking"] = thinking
                    messages += [nudge_msg, {"role": "user", "content": HELP_NUDGE}]
                    continue
                sql_failed = any(t.get("name") == "run_readonly_sql" and not t.get("ok") for t in traces)
                sql_ok = any(t.get("name") == "run_readonly_sql" and t.get("ok") for t in traces)
                if offer_tools and not calls and sql_failed and not sql_ok and not nudged_sql:
                    nudged_sql = True
                    yield "reset", {}
                    yield "status", {"text": "重寫查詢中"}
                    nudge_msg = {"role": "assistant", "content": content}
                    if thinking:
                        nudge_msg["thinking"] = thinking
                    messages += [nudge_msg, {"role": "user", "content": SQL_NUDGE}]
                    continue
                if offer_tools and not calls and not traces and _needs_fresh_lookup(question, content):
                    if not nudged:
                        nudged = True
                        yield "reset", {}
                        yield "status", {"text": "重新查詢中"}
                        nudge_msg = {"role": "assistant", "content": content}
                        if thinking:
                            nudge_msg["thinking"] = thinking
                        messages += [nudge_msg, {"role": "user", "content": NUDGE}]
                        continue
                    forced = None if forced_used else _forced_tool(question, tools)
                    if forced:
                        forced_used = True
                        yield "reset", {}
                        calls = [{"name": forced[0], "arguments": forced[1]}]
                    else:
                        final = UNGROUNDED_ANSWER
                        yield "delta", {"text": final}
                        break
                if not calls or not offer_tools:
                    final = content.strip()
                    shown = _TRACE_ECHO.sub("", final).strip()
                    if shown:
                        yield "delta", {"text": shown}
                    break
                if content:
                    yield "reset", {}
                assistant_msg = {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [{"function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls],
                }
                if thinking:
                    assistant_msg["thinking"] = thinking
                messages.append(assistant_msg)
                for call in calls:
                    tool_title = next((t.title for t in tools if t.name == call["name"]), call["name"])
                    yield "status", {"text": f"查詢中：{tool_title}"}
                    run = await run_tool(call["name"], call["arguments"], ctx)
                    trace = run.trace()
                    traces.append(trace)
                    yield "tool", {k: v for k, v in trace.items() if k != "card"}
                    if run.card:
                        yield "card", {"tool": run.name, **run.card}
                    if run.proposal:
                        proposals.append(run.proposal)
                        yield "proposal", run.proposal
                    messages.append({"role": "tool", "content": run.for_model(), "tool_name": run.name})
                yield "status", {"text": "整理回答中"}
        except Exception as exc:
            error = (str(exc) or type(exc).__name__)[:300]
            log_error(f"assistant failed: {type(exc).__name__}: {exc}")

    latency_ms = int((time.perf_counter() - started) * 1000)
    await audit_repo.awrite_audit(
        user["account"],
        "assistant_ask",
        target=f"assistant:{conversation_id}",
        detail={
            "question": question[:200],
            "tools": [t["name"] for t in traces],
            "proposals": [p["proposal_id"] for p in proposals],
            "page": page or None,
            "rounds": rounds,
            "latency_ms": latency_ms,
            "model": llm.model,
            "error": error,
        },
        ip=ip,
    )
    if error:
        yield "error", {"code": "ASSISTANT_FAILED", "message": "語言模型回應失敗，請稍後再試"}
        return

    links = {t["link"]["path"] for t in traces if t.get("link")}
    links.update(p["goto"]["path"] for p in proposals if p.get("goto"))
    final = _clean(final, links) or EMPTY_ANSWER
    saved = await repo.aadd_message(
        conversation_id,
        "assistant",
        final,
        tool_trace=traces,
        proposals=proposals,
        model=llm.model,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )
    conv = await repo.aget_conversation(user["user_id"], conversation_id)
    yield "done", {
        "message_id": saved["message_id"],
        "latency_ms": latency_ms,
        "content": final,
        "proposals": proposals,
        "title": (conv or {}).get("title"),
        "updated_at": (conv or {}).get("updated_at"),
    }
