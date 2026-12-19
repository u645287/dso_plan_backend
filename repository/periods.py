"""生效期間規則：[effective_from, effective_to)，迄日不含，effective_to 為空代表持續生效。"""
from __future__ import annotations

from datetime import date
from typing import Iterable, Optional

FAR_FUTURE = date(9999, 12, 31)


def as_date(value) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise ValueError("INVALID_DATE") from exc


def _end(value) -> date:
    return as_date(value) or FAR_FUTURE


def sort_periods(periods: Iterable[dict]) -> list[dict]:
    return sorted(periods, key=lambda p: as_date(p["effective_from"]))


def check_periods(periods: Iterable[dict]) -> None:
    """各段起日必填、迄日晚於起日、彼此不重疊；可以留空。"""
    ordered = sort_periods(periods)
    prev_end: Optional[date] = None
    for p in ordered:
        start = as_date(p.get("effective_from"))
        if start is None:
            raise ValueError("PERIOD_FROM_REQUIRED")
        end = as_date(p.get("effective_to"))
        if end is not None and end <= start:
            raise ValueError("PERIOD_RANGE_INVALID")
        if prev_end is not None and start < prev_end:
            raise ValueError("PERIOD_OVERLAP")
        prev_end = end or FAR_FUTURE


def merged_spans(periods: Iterable[dict]) -> list[tuple[date, date]]:
    """把首尾相接的期間合併成連續區段。"""
    spans: list[tuple[date, date]] = []
    for p in sort_periods(periods):
        start = as_date(p["effective_from"])
        end = _end(p.get("effective_to"))
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    return spans


def covered(start: date, end: date, periods: Iterable[dict]) -> bool:
    """[start, end) 是否完全落在期間聯集內。"""
    for s, e in merged_spans(periods):
        if s <= start and end <= e:
            return True
    return False


def derive_status(periods: Iterable[dict], day: date) -> str:
    """回傳 test／commercial；範圍外時，之後還有生效期間為 not_online，否則 retired。"""
    ordered = sort_periods(periods)
    if not ordered:
        return "not_online"
    for p in ordered:
        if as_date(p["effective_from"]) <= day < _end(p.get("effective_to")):
            return p.get("status") or "active"
    if any(as_date(p["effective_from"]) > day for p in ordered):
        return "not_online"
    return "retired"


def overlaps_year(periods: Iterable[dict], year: int) -> bool:
    ys, ye = date(year, 1, 1), date(year + 1, 1, 1)
    return any(s < ye and ys < e for s, e in merged_spans(periods))
