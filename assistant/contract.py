"""助理工具的共用契約：失敗下一步、範例字、對話依據。"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Optional

NEXT_STEPS = ("ask_user", "lookup", "search_help", "open_page")

_NEXT_BY_CODE = {
    "NOT_FOUND": "lookup",
    "AMBIGUOUS": "ask_user",
    "INVALID_ARGS": "ask_user",
    "UNGROUNDED": "ask_user",
    "MISSING_FIELDS": "ask_user",
    "PLACEHOLDER": "ask_user",
    "REPO_NOT_FOUND": "search_help",
    "BRANCH_MISMATCH": "open_page",
    "DETACHED_READONLY": "open_page",
    "MERGE_IN_PROGRESS": "open_page",
    "APPROVE_REQUIRED": "open_page",
    "PERMISSION_DENIED": "ask_user",
    "UNKNOWN_TOOL": "ask_user",
    "SQL_EMPTY": "ask_user",
    "SQL_FORBIDDEN": "lookup",
    "SQL_DENIED": "ask_user",
    "SQL_ERROR": "lookup",
    "SQL_NO_VIEW": "ask_user",
}

_PLACEHOLDER_TOKENS = (
    "yyyy-mm-dd",
    "yyyy/mm/dd",
    "名稱或代碼",
    "計畫年度（西元）",
    "例如 2027",
    "方塊備註",
)
_ISO = re.compile(r"(20\d{2})-(\d{1,2})-(\d{1,2})")
_CN_DAY = re.compile(r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日號]")
_YEAR = re.compile(r"20\d{2}")
_MAIN_BRANCH = re.compile(r"主分支|主線|\bmain\b", re.I)


def next_for(code: str, override: str = "") -> str:
    if override in NEXT_STEPS:
        return override
    return _NEXT_BY_CODE.get(code, "ask_user")


def fail_payload(
    code: str,
    message: str,
    *,
    next_step: str = "",
    missing: Optional[list[str]] = None,
    options: Optional[list[str]] = None,
    total: Optional[int] = None,
) -> dict:
    payload: dict[str, Any] = {
        "ok": False,
        "error": code,
        "message": message,
        "next": next_for(code, next_step),
    }
    if missing:
        payload["missing"] = list(missing)
    if options is not None:
        payload["options"] = list(options)
        payload["options_complete"] = total is None or total <= len(options)
    if total is not None:
        payload["total"] = total
    return payload


def field_descriptions(model: type) -> dict[str, str]:
    raw = model.model_json_schema()
    out: dict[str, str] = {}
    for name, spec in (raw.get("properties") or {}).items():
        spec = dict(spec)
        if "anyOf" in spec:
            choice = next((s for s in spec["anyOf"] if s.get("type") != "null"), {})
            spec.update(choice)
        out[name] = str(spec.get("description") or "")
    return out


def is_placeholder(value: Any, description: str = "") -> bool:
    if value is None or isinstance(value, (bool, int, float)):
        return False
    text = str(value).strip()
    if not text:
        return False
    low = text.lower()
    desc = (description or "").strip()
    if desc and text == desc:
        return True
    head = re.split(r"[；;]", desc, 1)[0].strip() if desc else ""
    if head and text == head:
        return True
    return any(token in low or token in text for token in _PLACEHOLDER_TOKENS)


def blob_of(user_texts: tuple[str, ...] | list[str]) -> str:
    return "\n".join(t for t in user_texts if t)


def mentioned(user_texts: tuple[str, ...] | list[str], value: Any) -> bool:
    if not user_texts:
        return True
    text = str(value or "").strip()
    if not text:
        return False
    return text.lower() in blob_of(user_texts).lower()


def _safe_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def date_evidence(user_texts: tuple[str, ...] | list[str]) -> tuple[set[date], set[tuple[int, int]], bool]:
    """回傳（完整日期, 月日, 是否出現過帶日的日期）。"""
    blob = blob_of(user_texts)
    dates: set[date] = set()
    month_days: set[tuple[int, int]] = set()
    last_year: Optional[int] = None
    years = [int(y) for y in _YEAR.findall(blob)]
    if years:
        last_year = years[0]
    for m in _ISO.finditer(blob):
        found = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if found:
            dates.add(found)
            month_days.add((found.month, found.day))
            last_year = found.year
    for m in _CN_DAY.finditer(blob):
        year = int(m.group(1)) if m.group(1) else last_year
        month, day = int(m.group(2)), int(m.group(3))
        month_days.add((month, day))
        if year:
            found = _safe_date(year, month, day)
            if found:
                dates.add(found)
                last_year = year
    return dates, month_days, bool(month_days)


def date_grounded(day: date, dates: set[date], month_days: set[tuple[int, int]], *, allow_prev: bool = False) -> bool:
    candidates = [day]
    if allow_prev:
        candidates.append(day - timedelta(days=1))
    for item in candidates:
        if item in dates or (item.month, item.day) in month_days:
            return True
    return False


def branch_mentioned(user_texts: tuple[str, ...] | list[str], name: str) -> bool:
    if not user_texts or not name:
        return False
    blob = blob_of(user_texts)
    if name == "main":
        return bool(_MAIN_BRANCH.search(blob))
    escaped = re.escape(name)
    if len(name) <= 2:
        return bool(re.search(rf"(?:分支\s*{escaped}|{escaped}\s*分支|\b{escaped}\b)", blob, re.I))
    return name.lower() in blob.lower()


def normalize_branch(name: Optional[str]) -> Optional[str]:
    text = str(name or "").strip()
    if not text:
        return None
    if text in {"主分支", "主線"} or text.lower() == "main":
        return "main"
    return text
