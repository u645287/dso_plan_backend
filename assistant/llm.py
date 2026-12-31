"""本機 Ollama 對話客戶端。串流時邊收文字邊回傳，工具呼叫在該輪結束時一起交出。"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional, Protocol

import httpx

from config import get_settings

_THINK_MODEL = re.compile(r"(?:^|/)(?:qwen3|gemma4|deepseek)", re.I)
_DEEP_THINK = re.compile(
    r"交叉|跨檢視|跨資料|JOIN|\bjoin\b|彙總|匯總|各燃料|分別有幾|統計|對照查出|唯讀\s*SQL|寫\s*SQL|占比|比例",
    re.I,
)
_SQL_TOOLS = {"describe_schema", "run_readonly_sql"}
_THINK_TIMEOUT_SEC = 180


def supports_think(model: str) -> bool:
    """qwen3 / qwen3.5 / gemma4 這類模型可用頂層 think 開關思考。"""
    return bool(_THINK_MODEL.search(model or ""))


def needs_deep_think(question: str, traces: Optional[list[dict]] = None) -> bool:
    """簡單題秒回；交叉彙總或已經走到 SQL 工具時才開深度思考。"""
    if any((t.get("name") in _SQL_TOOLS) for t in (traces or [])):
        return True
    return bool(_DEEP_THINK.search(question or ""))


@dataclass
class ChatChunk:
    text: str = ""
    thinking: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    done: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ChatModel(Protocol):
    model: str

    def stream(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        think: Optional[bool] = None,
    ) -> AsyncIterator[ChatChunk]: ...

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


_http: Optional[httpx.AsyncClient] = None


def _http_client() -> httpx.AsyncClient:
    global _http
    if _http is None or _http.is_closed:
        _http = httpx.AsyncClient()
    return _http


class OllamaChat:
    def __init__(self) -> None:
        s = get_settings()
        self.base_url = s.OLLAMA_BASE_URL.rstrip("/")
        self.model = s.OLLAMA_MODEL
        self.num_ctx = s.OLLAMA_NUM_CTX
        self.keep_alive = s.OLLAMA_KEEP_ALIVE
        self.think = s.OLLAMA_THINK
        self.timeout = s.ASSISTANT_TIMEOUT_SEC

    def _resolve_think(self, think: Optional[bool]) -> Optional[bool]:
        if not supports_think(self.model):
            return None
        if think is not None:
            return bool(think)
        return bool(self.think)

    def _payload(self, messages: list[dict], tools: Optional[list[dict]], think: Optional[bool] = None) -> dict:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0.1, "num_ctx": self.num_ctx},
        }
        if tools:
            payload["tools"] = tools
        resolved = self._resolve_think(think)
        if resolved is not None:
            payload["think"] = resolved
        return payload

    def warm_payload(self) -> dict:
        """預熱必須帶與正式提問相同的 num_ctx，否則第一次提問會重載模型。"""
        payload = self._payload([], None, think=False)
        payload["stream"] = False
        return payload

    def _is_xml_tool_error(self, message: str) -> bool:
        text = message or ""
        return "XML syntax error" in text or "unexpected end element" in text

    async def _stream_once(
        self,
        messages: list[dict],
        tools: Optional[list[dict]],
        think: Optional[bool],
        temperature: float,
    ) -> AsyncIterator[ChatChunk]:
        resolved = self._resolve_think(think)
        timeout_sec = max(self.timeout, _THINK_TIMEOUT_SEC) if resolved else self.timeout
        timeout = httpx.Timeout(timeout_sec, connect=5.0)
        payload = self._payload(messages, tools, think=resolved)
        payload["options"]["temperature"] = temperature
        client = _http_client()
        async with client.stream("POST", f"{self.base_url}/api/chat", json=payload, timeout=timeout) as resp:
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
                    thinking=message.get("thinking") or "",
                    tool_calls=_parse_calls(message),
                    done=bool(data.get("done")),
                    prompt_tokens=int(data.get("prompt_eval_count") or 0),
                    completion_tokens=int(data.get("eval_count") or 0),
                )

    async def stream(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        think: Optional[bool] = None,
    ) -> AsyncIterator[ChatChunk]:
        attempts: list[tuple[Optional[bool], float]] = [(think, 0.1)]
        last_error: Optional[Exception] = None
        index = 0
        while index < len(attempts):
            attempt_think, temperature = attempts[index]
            yielded = False
            try:
                async for chunk in self._stream_once(messages, tools, attempt_think, temperature):
                    yielded = True
                    yield chunk
                return
            except RuntimeError as exc:
                last_error = exc
                if yielded or not self._is_xml_tool_error(str(exc)) or index > 0:
                    raise
                # Qwen 3.5 在 think=false 時偶發工具 XML 解析失敗；實測加溫無效，改開思考後可正常叫工具。
                retry_think = True if supports_think(self.model) else attempt_think
                attempts.append((retry_think, 0.3))
            index += 1
        if last_error:
            raise last_error

    async def health(self) -> dict:
        try:
            res = await _http_client().get(f"{self.base_url}/api/tags", timeout=3.0)
            res.raise_for_status()
            names = {m.get("name") for m in res.json().get("models") or []}
        except Exception:
            return {"online": False, "model": self.model, "reason": "OLLAMA_DOWN"}
        if self.model not in names and f"{self.model}:latest" not in names:
            return {"online": False, "model": self.model, "reason": "MODEL_MISSING"}
        return {"online": True, "model": self.model, "reason": None}

    async def warm(self) -> None:
        """用與正式提問相同的上下文長度載入模型，第一個問題才不用重載。"""
        key = id(asyncio.get_running_loop())
        lock = _warm_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _warm_locks[key] = lock
        async with lock:
            try:
                await _http_client().post(
                    f"{self.base_url}/api/chat",
                    json=self.warm_payload(),
                    timeout=httpx.Timeout(self.timeout, connect=5.0),
                )
            except Exception:
                pass


_gates: dict[int, asyncio.Semaphore] = {}
_busy_users: dict[str, float] = {}
_warm_locks: dict[int, asyncio.Lock] = {}
_warm_tasks: set[asyncio.Task] = set()


def schedule_warm(model: Optional[ChatModel] = None) -> None:
    """背景預熱；啟動與 /assistant/status 共用，避免重複載入。"""
    chat = model or get_chat_model()
    task = asyncio.create_task(chat.warm())
    _warm_tasks.add(task)
    task.add_done_callback(_warm_tasks.discard)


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


async def aclose() -> None:
    global _http
    if _http is not None and not _http.is_closed:
        await _http.aclose()
    _http = None
