"""地端操作說明嵌入。優先用本機 Ollama embedding 模型，失敗時退回字元 n-gram 向量。"""
from __future__ import annotations

import hashlib
import math
from typing import Optional

import httpx

from config import get_settings

_DIM = 256
_cache: dict[str, list[float]] = {}
_ollama_ok: Optional[bool] = None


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


def _ollama_embed(text: str) -> Optional[list[float]]:
    global _ollama_ok
    settings = get_settings()
    model = (settings.OLLAMA_EMBED_MODEL or "").strip()
    if not model or _ollama_ok is False:
        return None
    base = settings.OLLAMA_BASE_URL.rstrip("/")
    try:
        with httpx.Client(timeout=8.0) as client:
            res = client.post(f"{base}/api/embeddings", json={"model": model, "prompt": text})
            if res.status_code >= 400:
                res = client.post(f"{base}/api/embed", json={"model": model, "input": text})
            res.raise_for_status()
            data = res.json()
    except Exception:
        _ollama_ok = False
        return None
    vec = data.get("embedding")
    if not vec and data.get("embeddings"):
        vec = data["embeddings"][0]
    if not isinstance(vec, list) or not vec:
        _ollama_ok = False
        return None
    _ollama_ok = True
    return _normalize([float(x) for x in vec])


def embed(text: str) -> list[float]:
    key = text or ""
    cached = _cache.get(key)
    if cached is not None:
        return cached
    vec = _ollama_embed(key) or local_embed(key)
    _cache[key] = vec
    return vec
