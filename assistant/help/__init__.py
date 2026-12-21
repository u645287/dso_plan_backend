"""操作說明檢索：讀 assistant/help/*.md，依權限過濾後用字詞重疊計分。"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

_DIR = Path(__file__).resolve().parent
_WORD = re.compile(r"[A-Za-z0-9_.]+|[\u4e00-\u9fff]+")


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
    return {
        "slug": path.stem,
        "title": title,
        "path": meta.get("path") or None,
        "permission": meta.get("permission") or None,
        "content": body,
        "_title_terms": _terms(title + " " + keywords),
        "_body_terms": _terms(body),
    }


@lru_cache(maxsize=1)
def load_docs() -> tuple[dict, ...]:
    return tuple(_parse(p) for p in sorted(_DIR.glob("*.md")))


def _score(wanted: set[str], doc: dict) -> int:
    return 3 * len(wanted & doc["_title_terms"]) + len(wanted & doc["_body_terms"])


def search(query: str, permissions: set[str], limit: int = 2) -> list[dict]:
    wanted = _terms(query)
    if not wanted:
        return []
    scored = []
    for doc in load_docs():
        if doc["permission"] and doc["permission"] not in permissions:
            continue
        score = _score(wanted, doc)
        if score:
            scored.append((score, doc))
    scored.sort(key=lambda item: -item[0])
    return [{k: v for k, v in doc.items() if not k.startswith("_")} for _, doc in scored[:limit]]


def restricted(query: str, permissions: set[str], best_allowed: int) -> list[dict]:
    """比使用者可讀的說明更相符、但需要其他權限的說明：只回標題與權限，不回內容。"""
    wanted = _terms(query)
    out = []
    for doc in load_docs():
        if doc["permission"] and doc["permission"] not in permissions:
            score = _score(wanted, doc)
            if score > best_allowed:
                out.append((score, {"title": doc["title"], "permission": doc["permission"]}))
    out.sort(key=lambda item: -item[0])
    return [d for _, d in out[:1]]


def best_score(query: str, hits: list[dict]) -> int:
    wanted = _terms(query)
    docs = {d["slug"]: d for d in load_docs()}
    return max((_score(wanted, docs[h["slug"]]) for h in hits if h.get("slug") in docs), default=0)
