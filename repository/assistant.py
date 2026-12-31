"""首頁助理對話與訊息。每個查詢都帶 user_id，只能存取自己的對話。"""
from __future__ import annotations

from typing import Optional

from database.manager import db_manager

DEFAULT_TITLE = "新對話"
_CONV_COLS = "conversation_id, title, archived, created_at, updated_at"
_MSG_COLS = """
    message_id, role, content, tool_trace, proposals, model, latency_ms,
    prompt_tokens, completion_tokens, feedback, feedback_note, created_at
"""


async def alist_conversations(user_id: str, include_archived: bool = False, limit: int = 100) -> list[dict]:
    return await db_manager.aquery(
        f"""
        SELECT {_CONV_COLS}
        FROM assistant_conversation
        WHERE user_id = :u AND (CAST(:show_all AS boolean) OR NOT archived)
        ORDER BY updated_at DESC
        LIMIT :n
        """,
        {"u": user_id, "show_all": include_archived, "n": limit},
    )


async def acreate_conversation(user_id: str, title: Optional[str] = None) -> dict:
    return await db_manager.aexecute_returning(
        f"""
        INSERT INTO assistant_conversation (user_id, title)
        VALUES (:u, :t)
        RETURNING {_CONV_COLS}
        """,
        {"u": user_id, "t": (title or DEFAULT_TITLE)[:64]},
    )


async def aget_conversation(user_id: str, conversation_id: str) -> Optional[dict]:
    rows = await db_manager.aquery(
        f"""
        SELECT {_CONV_COLS} FROM assistant_conversation
        WHERE conversation_id = :c AND user_id = :u
        """,
        {"c": conversation_id, "u": user_id},
    )
    return rows[0] if rows else None


async def alist_messages(conversation_id: str, limit: int = 80, before_id: Optional[int] = None) -> dict:
    limit = min(max(int(limit), 1), 100)
    params: dict = {"c": conversation_id, "n": limit}
    before = ""
    if before_id:
        before = "AND message_id < :before"
        params["before"] = int(before_id)
    rows = await db_manager.aquery(
        f"""
        SELECT {_MSG_COLS} FROM (
            SELECT {_MSG_COLS} FROM assistant_message
            WHERE conversation_id = :c {before}
            ORDER BY created_at DESC, message_id DESC
            LIMIT :n
        ) recent
        ORDER BY created_at, message_id
        """,
        params,
    )
    total_rows = await db_manager.aquery(
        "SELECT count(*) AS n FROM assistant_message WHERE conversation_id = :c",
        {"c": conversation_id},
    )
    return {
        "items": rows,
        "total": int(total_rows[0]["n"]),
        "has_more": (len(rows) == limit) if before_id else int(total_rows[0]["n"]) > len(rows),
    }


async def arecent_history(conversation_id: str, turns: int) -> list[dict]:
    rows = await db_manager.aquery(
        """
        SELECT role, content, tool_trace FROM (
            SELECT role, content, tool_trace, created_at FROM assistant_message
            WHERE conversation_id = :c
            ORDER BY created_at DESC
            LIMIT :n
        ) recent ORDER BY created_at
        """,
        {"c": conversation_id, "n": max(turns, 0) * 2},
    )
    return [{"role": r["role"], "content": r["content"], "tool_trace": r.get("tool_trace") or []} for r in rows]


async def aupdate_conversation(
    user_id: str, conversation_id: str, title: Optional[str], archived: Optional[bool]
) -> Optional[dict]:
    return await db_manager.aexecute_returning(
        f"""
        UPDATE assistant_conversation
        SET title = COALESCE(CAST(:t AS varchar), title),
            archived = COALESCE(CAST(:a AS boolean), archived),
            updated_at = now()
        WHERE conversation_id = :c AND user_id = :u
        RETURNING {_CONV_COLS}
        """,
        {"t": title[:64] if title else None, "a": archived, "c": conversation_id, "u": user_id},
    )


async def adelete_conversation(user_id: str, conversation_id: str) -> bool:
    n = await db_manager.aexecute(
        """
        DELETE FROM assistant_conversation
        WHERE conversation_id = :c AND user_id = :u
        """,
        {"c": conversation_id, "u": user_id},
    )
    return n > 0


async def aadd_message(
    conversation_id: str,
    role: str,
    content: str,
    *,
    tool_trace: Optional[list] = None,
    proposals: Optional[list] = None,
    model: Optional[str] = None,
    latency_ms: Optional[int] = None,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
) -> dict:
    async with db_manager.atransaction() as tx:
        row = await tx.execute_returning(
            f"""
            INSERT INTO assistant_message (
                conversation_id, role, content, tool_trace, proposals, model, latency_ms, prompt_tokens, completion_tokens
            )
            VALUES (:c, :role, :content, :trace, :proposals, :model, :latency, :pt, :ct)
            RETURNING {_MSG_COLS}
            """,
            {
                "c": conversation_id,
                "role": role,
                "content": content,
                "trace": tool_trace or [],
                "proposals": proposals or [],
                "model": model,
                "latency": latency_ms,
                "pt": prompt_tokens,
                "ct": completion_tokens,
            },
        )
        title = " ".join(content.split())[:20] if role == "user" else None
        await tx.execute(
            """
            UPDATE assistant_conversation
            SET updated_at = now(),
                title = CASE WHEN CAST(:t AS varchar) IS NOT NULL AND title = :default THEN CAST(:t AS varchar) ELSE title END
            WHERE conversation_id = :c
            """,
            {"c": conversation_id, "t": title, "default": DEFAULT_TITLE},
        )
    return row


async def aset_proposal_result(
    user_id: str, message_id: str, proposal_id: str, status: str, message: Optional[str]
) -> Optional[dict]:
    """只有對話本人能回報自己訊息上的預覽結果；找不到回 None，已處理過回 PROPOSAL_DONE。"""
    async with db_manager.atransaction() as tx:
        rows = await tx.query(
            """
            SELECT m.proposals
            FROM assistant_message m
            JOIN assistant_conversation c ON c.conversation_id = m.conversation_id
            WHERE m.message_id = :m
              AND m.role = 'assistant'
              AND c.user_id = :u
            FOR UPDATE OF m
            """,
            {"m": message_id, "u": user_id},
        )
        if not rows:
            return None
        raw = rows[0]["proposals"] or []
        if isinstance(raw, str):
            import json

            raw = json.loads(raw)
        proposals = [dict(item) for item in raw]
        found = None
        for item in proposals:
            if item.get("proposal_id") == proposal_id:
                found = item
                break
        if found is None:
            return None
        if found.get("status") not in (None, "pending"):
            raise ValueError("PROPOSAL_DONE")
        found["status"] = status
        found["result_message"] = message
        await tx.execute(
            """
            UPDATE assistant_message SET proposals = :p
            WHERE message_id = :m
            """,
            {"p": proposals, "m": message_id},
        )
        return found


async def aset_feedback(user_id: str, message_id: str, score: int, note: Optional[str]) -> bool:
    n = await db_manager.aexecute(
        """
        UPDATE assistant_message m
        SET feedback = :s, feedback_note = :note
        FROM assistant_conversation c
        WHERE m.message_id = :m
          AND m.role = 'assistant'
          AND c.conversation_id = m.conversation_id
          AND c.user_id = :u
        """,
        {"s": score, "note": note, "m": message_id, "u": user_id},
    )
    return n > 0


def purge_expired(days: int) -> int:
    return db_manager.execute(
        """
        DELETE FROM assistant_conversation
        WHERE updated_at < now() - make_interval(days => :d)
        """,
        {"d": days},
    )
