"""操作說明檢索：讀 assistant/help/*.md，依權限過濾後用地端嵌入排序。"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from assistant.help.embed import aembed, cosine, embed

_DIR = Path(__file__).resolve().parent
_WORD = re.compile(r"[A-Za-z0-9_.]+|[\u4e00-\u9fff]+")
_doc_vecs: dict[str, list[float]] = {}


def _terms(text: str) -> set[str]:
    out: set[str] = set()
    for token in _WORD.findall(text.lower()):
        if token[0].isascii():
            out.add(token)
            continue
        if len(token) == 1:
            out.add(token)
        out.update(token[i : i + 2] for i in range(len(token) - 1))
    return out


def _parse(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = raw
    if raw.startswith("---"):
        head, _, body = raw[3:].partition("\n---")
        for line in head.strip().splitlines():
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
    body = body.strip()
    title = meta.get("title") or path.stem
    keywords = meta.get("keywords", "")
    blob = f"{title} {keywords} {body}"
    return {
        "slug": path.stem,
        "title": title,
        "path": meta.get("path") or None,
        "permission": meta.get("permission") or None,
        "content": body,
        "_title_terms": _terms(title + " " + keywords),
        "_body_terms": _terms(body),
        "_blob": blob,
    }


@lru_cache(maxsize=1)
def load_docs() -> tuple[dict, ...]:
    return tuple(_parse(p) for p in sorted(_DIR.glob("*.md")))


def _keyword_score(wanted: set[str], doc: dict) -> int:
    return 3 * len(wanted & doc["_title_terms"]) + len(wanted & doc["_body_terms"])


def _score(query: str, wanted: set[str], doc: dict, query_vec: list[float], doc_vec: list[float]) -> float:
    keyword = _keyword_score(wanted, doc)
    semantic = cosine(query_vec, doc_vec)
    return keyword + 8.0 * max(semantic, 0.0)


async def _doc_vec(doc: dict) -> list[float]:
    slug = doc["slug"]
    cached = _doc_vecs.get(slug)
    if cached is not None:
        return cached
    vec = await aembed(doc["_blob"])
    _doc_vecs[slug] = vec
    return vec


async def apreheat() -> None:
    for doc in load_docs():
        await _doc_vec(doc)


async def asearch_bundle(query: str, permissions: set[str], limit: int = 2) -> dict:
    wanted = _terms(query)
    if not wanted and not (query or "").strip():
        return {"hits": [], "restricted": [], "best": 0.0}
    query_vec = await aembed(query)
    allowed: list[tuple[float, dict]] = []
    locked: list[tuple[float, dict]] = []
    for doc in load_docs():
        score = _score(query, wanted, doc, query_vec, await _doc_vec(doc))
        public = {k: v for k, v in doc.items() if not k.startswith("_")}
        if doc["permission"] and doc["permission"] not in permissions:
            locked.append((score, {"title": doc["title"], "permission": doc["permission"]}))
            continue
        if score > 0.15:
            allowed.append((score, public))
    allowed.sort(key=lambda item: -item[0])
    hits = [doc for _, doc in allowed[:limit]]
    best = allowed[0][0] if allowed else 0.0
    locked.sort(key=lambda item: -item[0])
    restricted = [d for score, d in locked[:1] if score > best]
    return {"hits": hits, "restricted": restricted, "best": best}


async def asearch(query: str, permissions: set[str], limit: int = 2) -> list[dict]:
    return (await asearch_bundle(query, permissions, limit))["hits"]


def search(query: str, permissions: set[str], limit: int = 2) -> list[dict]:
    wanted = _terms(query)
    if not wanted and not (query or "").strip():
        return []
    query_vec = embed(query)
    scored = []
    for doc in load_docs():
        if doc["permission"] and doc["permission"] not in permissions:
            continue
        doc_vec = _doc_vecs.get(doc["slug"]) or embed(doc["_blob"])
        score = _score(query, wanted, doc, query_vec, doc_vec)
        if score > 0.15:
            scored.append((score, doc))
    scored.sort(key=lambda item: -item[0])
    return [{k: v for k, v in doc.items() if not k.startswith("_")} for _, doc in scored[:limit]]


def restricted(query: str, permissions: set[str], best_allowed: float) -> list[dict]:
    """比使用者可讀的說明更相符、但需要其他權限的說明：只回標題與權限，不回內容。"""
    wanted = _terms(query)
    query_vec = embed(query)
    out = []
    for doc in load_docs():
        if doc["permission"] and doc["permission"] not in permissions:
            doc_vec = _doc_vecs.get(doc["slug"]) or embed(doc["_blob"])
            score = _score(query, wanted, doc, query_vec, doc_vec)
            if score > best_allowed:
                out.append((score, {"title": doc["title"], "permission": doc["permission"]}))
    out.sort(key=lambda item: -item[0])
    return [d for _, d in out[:1]]


def best_score(query: str, hits: list[dict]) -> float:
    wanted = _terms(query)
    query_vec = embed(query)
    docs = {d["slug"]: d for d in load_docs()}
    return max(
        (
            _score(query, wanted, docs[h["slug"]], query_vec, _doc_vecs.get(h["slug"]) or embed(docs[h["slug"]]["_blob"]))
            for h in hits
            if h.get("slug") in docs
        ),
        default=0.0,
    )
