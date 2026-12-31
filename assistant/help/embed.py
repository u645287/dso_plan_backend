"""地端操作說明嵌入。優先用本機 Ollama embedding 模型，失敗時退回字元 n-gram 向量。"""
from __future__ import annotations

import asyncio
import hashlib
import math
from typing import Optional

import httpx

from config import get_settings

_DIM = 256
_cache: dict[str, list[float]] = {}
_ollama_ok: Optional[bool] = None
_aclient: Optional[httpx.AsyncClient] = None
_client_lock = asyncio.Lock()


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def local_embed(text: str) -> list[float]:
    vec = [0.0] * _DIM
    blob = (text or "").lower()
    grams = [blob[i : i + 2] for i in range(max(len(blob) - 1, 0))] or [blob]
    for gram in grams:
        digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=2).digest()
        vec[int.from_bytes(digest, "little") % _DIM] += 1.0
    return _normalize(vec)


def cosine(a: list[float], b: list[float]) -> float:
    n = min(len(a), len(b))
    return sum(a[i] * b[i] for i in range(n))


async def _async_client() -> httpx.AsyncClient:
    global _aclient
    if _aclient is not None and not _aclient.is_closed:
        return _aclient
    async with _client_lock:
        if _aclient is None or _aclient.is_closed:
            _aclient = httpx.AsyncClient(timeout=8.0)
        return _aclient


async def aclose() -> None:
    global _aclient
    if _aclient is not None and not _aclient.is_closed:
        await _aclient.aclose()
    _aclient = None


def _parse_embed_payload(data: dict) -> Optional[list[float]]:
    vec = data.get("embedding")
    if not vec and data.get("embeddings"):
        vec = data["embeddings"][0]
    if not isinstance(vec, list) or not vec:
        return None
    return _normalize([float(x) for x in vec])


async def _ollama_embed(text: str) -> Optional[list[float]]:
    global _ollama_ok
    settings = get_settings()
    model = (settings.OLLAMA_EMBED_MODEL or "").strip()
    if not model or _ollama_ok is False:
        return None
    base = settings.OLLAMA_BASE_URL.rstrip("/")
    try:
        client = await _async_client()
        res = await client.post(f"{base}/api/embeddings", json={"model": model, "prompt": text})
        if res.status_code >= 400:
            res = await client.post(f"{base}/api/embed", json={"model": model, "input": text})
        res.raise_for_status()
        data = res.json()
    except Exception:
        _ollama_ok = False
        return None
    vec = _parse_embed_payload(data)
    if vec is None:
        _ollama_ok = False
        return None
    _ollama_ok = True
    return vec


async def aembed(text: str) -> list[float]:
    key = text or ""
    cached = _cache.get(key)
    if cached is not None:
        return cached
    vec = await _ollama_embed(key) or local_embed(key)
    _cache[key] = vec
    return vec


def embed(text: str) -> list[float]:
    key = text or ""
    cached = _cache.get(key)
    if cached is not None:
        return cached
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        vec = asyncio.run(aembed(key))
        return vec
    vec = local_embed(key)
    _cache[key] = vec
    return vec
