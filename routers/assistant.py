from typing import Annotated

import orjson

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import StreamingResponse

from api_response import ApiError, ok
from assistant import llm as llm_mod
from assistant import orchestrator
from assistant.tools import allowed_tools
from config import get_settings
from dependencies.auth import require_permission
from repository import assistant as repo
from repository import audit as audit_repo
from schemas.assistant_schemas import (
    ConversationCreateBody,
    ConversationUpdateBody,
    FeedbackBody,
    MessageBody,
    ProposalResultBody,
)

settings = get_settings()
router = APIRouter(prefix=f"{settings.API_PREFIX}/assistant", tags=["首頁助理"])

_PERM = "assistant.use"
IdPath = Annotated[int, Path(ge=1)]
ProposalPath = Annotated[str, Path(pattern=r"^[0-9a-fA-F-]{36}$")]

_SUGGESTIONS = (
    (None, "今天系統有什麼需要注意的？"),
    ("power.outage.view", "今年 main 目前排了幾個大修方塊？"),
    ("power.outage.view", "大修排程最近是誰 commit 的？改了什麼？"),
    ("power.outage.view", "6 月有哪些機組在大修？合計多少 MW？"),
    ("power.unit.manage", "目前商轉中的燃煤機組有哪些？"),
    ("admin.users", "最近 7 天有誰登入失敗？"),
    ("admin.api_keys", "有哪些 API KEY 快到期了？"),
    (None, "怎麼把我的分支合併到 main？"),
)


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


async def _owned(user: dict, conversation_id: str) -> dict:
    conv = await repo.aget_conversation(user["user_id"], conversation_id)
    if conv is None:
        raise ApiError(404, "找不到這段對話", "CONVERSATION_NOT_FOUND")
    return conv


@router.get("/status")
async def status(user: dict = Depends(require_permission(_PERM)), model: llm_mod.ChatModel = Depends(llm_mod.get_chat_model)):
    perms = set(user.get("permissions") or [])
    health = await model.health() if settings.ASSISTANT_ENABLED else {"online": False, "model": model.model, "reason": "DISABLED"}
    if health["online"]:
        llm_mod.schedule_warm(model)
    return ok(
        {
            **health,
            "tools": [{"name": t.name, "title": t.title} for t in allowed_tools(perms)],
            "suggestions": [text for perm, text in _SUGGESTIONS if perm is None or perm in perms][:6],
        }
    )


@router.get("/conversations")
async def list_conversations(user: dict = Depends(require_permission(_PERM))):
    return ok(await repo.alist_conversations(user["user_id"]))


@router.post("/conversations")
async def create_conversation(body: ConversationCreateBody, user: dict = Depends(require_permission(_PERM))):
    return ok(await repo.acreate_conversation(user["user_id"], body.title))


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: IdPath,
    limit: Annotated[int, Query(ge=1, le=100)] = 80,
    before_id: Annotated[int | None, Query(ge=1)] = None,
    user: dict = Depends(require_permission(_PERM)),
):
    conv = await _owned(user, conversation_id)
    page = await repo.alist_messages(str(conversation_id), limit=limit, before_id=before_id)
    return ok({**conv, "messages": page["items"], "message_total": page["total"], "has_more": page["has_more"]})


@router.patch("/conversations/{conversation_id}")
async def update_conversation(
    conversation_id: IdPath, body: ConversationUpdateBody, user: dict = Depends(require_permission(_PERM))
):
    row = await repo.aupdate_conversation(user["user_id"], conversation_id, body.title, body.archived)
    if row is None:
        raise ApiError(404, "找不到這段對話", "CONVERSATION_NOT_FOUND")
    return ok(row)


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: IdPath, user: dict = Depends(require_permission(_PERM))):
    if not await repo.adelete_conversation(user["user_id"], conversation_id):
        raise ApiError(404, "找不到這段對話", "CONVERSATION_NOT_FOUND")
    return ok(None, "已刪除對話")


def _sse(event: str, data: dict) -> str:
    payload = orjson.dumps(data, default=str).decode("utf-8")
    return f"event: {event}\ndata: {payload}\n\n"


@router.post("/conversations/{conversation_id}/messages")
async def ask(
    conversation_id: IdPath,
    body: MessageBody,
    request: Request,
    user: dict = Depends(require_permission(_PERM)),
    model: llm_mod.ChatModel = Depends(llm_mod.get_chat_model),
):
    await _owned(user, conversation_id)
    if not settings.ASSISTANT_ENABLED:
        raise ApiError(503, "助理目前停用", "ASSISTANT_DISABLED")
    health = await model.health()
    if not health["online"]:
        raise ApiError(503, "助理離線：本機語言模型沒有啟動或尚未下載模型", "ASSISTANT_OFFLINE", health)
    if not llm_mod.claim_user(user["user_id"]):
        raise ApiError(429, "上一個問題還在回答中，請稍候", "ASSISTANT_BUSY")

    question = body.content.strip()
    ip = _ip(request)
    page = body.page_context.model_dump(exclude_none=True) if body.page_context else None

    async def events():
        try:
            async for event, data in orchestrator.answer(user, conversation_id, question, model, ip, page):
                yield _sse(event, data)
        finally:
            llm_mod.release_user(user["user_id"])

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/messages/{message_id}/feedback")
async def feedback(message_id: IdPath, body: FeedbackBody, user: dict = Depends(require_permission(_PERM))):
    if not await repo.aset_feedback(user["user_id"], message_id, body.score, body.note):
        raise ApiError(404, "找不到這則回答", "MESSAGE_NOT_FOUND")
    return ok(None, "已收到回饋")


@router.post("/messages/{message_id}/proposals/{proposal_id}/result")
async def proposal_result(
    message_id: IdPath,
    proposal_id: ProposalPath,
    body: ProposalResultBody,
    request: Request,
    user: dict = Depends(require_permission(_PERM)),
):
    try:
        row = await repo.aset_proposal_result(
            user["user_id"], message_id, proposal_id, body.status, body.message
        )
    except ValueError as exc:
        if str(exc) == "PROPOSAL_DONE":
            raise ApiError(409, "這則預覽已經處理過", "PROPOSAL_DONE") from exc
        raise
    if row is None:
        raise ApiError(404, "找不到這則預覽", "PROPOSAL_NOT_FOUND")
    await audit_repo.awrite_audit(
        user["account"],
        "assistant_proposal",
        target=f"assistant:{message_id}",
        detail={
            "proposal_id": proposal_id,
            "kind": row.get("kind"),
            "title": row.get("title"),
            "status": body.status,
            "message": (body.message or "")[:200],
        },
        ip=_ip(request),
    )
    return ok(row, "已記錄預覽結果")
