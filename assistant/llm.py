"""本機 Ollama 對話客戶端。串流時邊收文字邊回傳，工具呼叫在該輪結束時一起交出。"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional, Protocol

import httpx

from config import get_settings


@dataclass
class ChatChunk:
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    done: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ChatModel(Protocol):
    model: str

    def stream(self, messages: list[dict], tools: Optional[list[dict]] = None) -> AsyncIterator[ChatChunk]: ...

    async def health(self) -> dict: ...

    async def warm(self) -> None: ...


def _parse_calls(message: dict) -> list[dict]:
    calls = []
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        calls.append({"name": fn.get("name") or "", "arguments": args if isinstance(args, dict) else {}})
    return calls


class OllamaChat:
    def __init__(self) -> None:
        s = get_settings()
        self.base_url = s.OLLAMA_BASE_URL.rstrip("/")
        self.model = s.OLLAMA_MODEL
        self.num_ctx = s.OLLAMA_NUM_CTX
        self.keep_alive = s.OLLAMA_KEEP_ALIVE
        self.think = s.OLLAMA_THINK
        self.timeout = s.ASSISTANT_TIMEOUT_SEC

    def _payload(self, messages: list[dict], tools: Optional[list[dict]]) -> dict:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0.1, "num_ctx": self.num_ctx},
        }
        if tools:
            payload["tools"] = tools
        if self.model.startswith("qwen3"):
            payload["think"] = self.think
        return payload

    async def stream(self, messages: list[dict], tools: Optional[list[dict]] = None) -> AsyncIterator[ChatChunk]:
        timeout = httpx.Timeout(self.timeout, connect=5.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", f"{self.base_url}/api/chat", json=self._payload(messages, tools)) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")[:300]
                    raise RuntimeError(f"Ollama {resp.status_code}: {body}")
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise RuntimeError(f"Ollama: {data['error']}")
                    message = data.get("message") or {}
                    yield ChatChunk(
                        text=message.get("content") or "",
                        tool_calls=_parse_calls(message),
                        done=bool(data.get("done")),
                        prompt_tokens=int(data.get("prompt_eval_count") or 0),
                        completion_tokens=int(data.get("eval_count") or 0),
                    )

    async def health(self) -> dict:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                res = await client.get(f"{self.base_url}/api/tags")
                res.raise_for_status()
                names = {m.get("name") for m in res.json().get("models") or []}
        except Exception:
            return {"online": False, "model": self.model, "reason": "OLLAMA_DOWN"}
        if self.model not in names and f"{self.model}:latest" not in names:
            return {"online": False, "model": self.model, "reason": "MODEL_MISSING"}
        return {"online": True, "model": self.model, "reason": None}

    async def warm(self) -> None:
        """送空訊息讓 Ollama 先把模型載入顯存，第一個問題才不用等載入。"""
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=5.0)) as client:
                await client.post(
                    f"{self.base_url}/api/chat",
                    json={"model": self.model, "messages": [], "keep_alive": self.keep_alive},
                )
        except Exception:
            pass


_gates: dict[int, asyncio.Semaphore] = {}
_busy_users: dict[str, float] = {}


def gate() -> asyncio.Semaphore:
    key = id(asyncio.get_running_loop())
    if key not in _gates:
        _gates[key] = asyncio.Semaphore(max(get_settings().ASSISTANT_CONCURRENCY, 1))
    return _gates[key]


def claim_user(user_id: str) -> bool:
    """同一人同時只能有一個提問。串流若在開始前就斷線不會釋放，所以佔用超過兩倍逾時就視為失效。"""
    now = time.monotonic()
    since = _busy_users.get(user_id)
    if since is not None and now - since < 2 * get_settings().ASSISTANT_TIMEOUT_SEC:
        return False
    _busy_users[user_id] = now
    return True


def release_user(user_id: str) -> None:
    _busy_users.pop(user_id, None)


_default: Optional[OllamaChat] = None


def get_chat_model() -> ChatModel:
    global _default
    if _default is None:
        _default = OllamaChat()
    return _default
