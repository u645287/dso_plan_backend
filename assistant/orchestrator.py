"""一次提問的流程：組提示 → 工具迴圈（邊串流邊執行）→ 存訊息 → 寫稽核。以事件序列回傳給 SSE。"""
from __future__ import annotations

import json
import re
import time
from typing import AsyncIterator, Optional

from assistant.llm import ChatModel, gate
from assistant.prompts import system_prompt
from assistant.tools import Tool, ToolContext, allowed_tools, run_tool
from config import get_settings
from logsetting.log_utils import log_error
from repository import assistant as repo
from repository import audit as audit_repo
from repository import home

Event = tuple[str, dict]
EMPTY_ANSWER = "抱歉，這次沒有產生回答，請換個說法再問一次。"
NUDGE = "你剛才沒有呼叫任何工具就給出了資料。請先呼叫最合適的工具取得資料再回答；若真的沒有工具可查，就直接說查不到，不要編造。"
FORM_NUDGE = "若對應工具會準備預設表單，請立刻呼叫該工具，只帶使用者已經說出的欄位，沒說的留空。不要追問細目，也不要在沒有工具結果時說已準備表單或請使用者前往填寫。"
_HELPISH = re.compile(r"怎麼|如何|怎樣|要去哪|在哪裡|步驟|可以做什麼")
_FORM_ASK = re.compile(r"新增|建立|加一?[座台個筆]")
_FORM_CLAIM = re.compile(r"前往填寫|預設表單")

_DIGITS = re.compile(r"\d")
_FENCE = re.compile(r"```[a-zA-Z]*\n.*?```", re.S)
_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def _looks_ungrounded(content: str) -> bool:
    return "```" in content or bool(_DIGITS.search(content))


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


def _clean(content: str, links: set[str]) -> str:
    """去掉模型自己寫的 JSON 區塊與不是工具回傳的連結，避免假資料或假網址出現在畫面上。"""
    text = _FENCE.sub("", content)
    text = _MD_LINK.sub(lambda m: m.group(0) if m.group(2) in links else m.group(1), text)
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
    ctx = ToolContext(user=user, today=await home.atoday())
    tools = allowed_tools(ctx.permissions)
    schemas = [t.schema() for t in tools]
    names = {t.name for t in tools}
    page = _page_context(page_context)

    history = await repo.arecent_history(conversation_id, settings.ASSISTANT_HISTORY_TURNS)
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
    nudged_form = False
    prompt_tokens = completion_tokens = 0
    error: str | None = None

    lock = gate()
    if lock.locked():
        yield "status", {"text": "排隊中"}
    async with lock:
        yield "status", {"text": "思考中"}
        try:
            for rounds in range(1, settings.ASSISTANT_MAX_TOOL_ROUNDS + 2):
                offer_tools = rounds <= settings.ASSISTANT_MAX_TOOL_ROUNDS
                parts: list[str] = []
                calls: list[dict] = []
                async for chunk in llm.stream(messages, schemas if offer_tools else None):
                    if chunk.text:
                        parts.append(chunk.text)
                        yield "delta", {"text": chunk.text}
                    calls.extend(chunk.tool_calls)
                    if chunk.done:
                        prompt_tokens += chunk.prompt_tokens
                        completion_tokens += chunk.completion_tokens
                content = "".join(parts)
                if offer_tools and not calls:
                    calls = _inline_call(content, names)
                if offer_tools and not calls and not nudged_form and _needs_form_tool(question, content, traces, proposals, tools):
                    nudged_form = True
                    yield "reset", {}
                    yield "status", {"text": "準備表單中"}
                    messages += [{"role": "assistant", "content": content}, {"role": "user", "content": FORM_NUDGE}]
                    continue
                if offer_tools and not calls and not traces and not nudged and _looks_ungrounded(content):
                    nudged = True
                    yield "reset", {}
                    yield "status", {"text": "重新查詢中"}
                    messages += [{"role": "assistant", "content": content}, {"role": "user", "content": NUDGE}]
                    continue
                if not calls or not offer_tools:
                    final = content.strip()
                    break
                if content:
                    yield "reset", {}
                messages.append(
                    {
                        "role": "assistant",
                        "content": content,
                        "tool_calls": [{"function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls],
                    }
                )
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
            error = str(exc)[:300]
            log_error(f"assistant failed: {exc}")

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
    yield "done", {
        "message_id": saved["message_id"],
        "latency_ms": latency_ms,
        "content": final,
        "proposals": proposals,
    }
