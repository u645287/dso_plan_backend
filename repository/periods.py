"""生效期間規則：[effective_from, effective_to)，迄日不含。

實體機組起日可空，空白代表從最早開始生效；迄日可空，空白代表持續。
展開後的期間不可重疊，同一天只會有一種狀態。
"""
from __future__ import annotations

from datetime import date
from typing import Iterable, Optional

FAR_FUTURE = date(9999, 12, 31)
BEGINNING = date.min


def as_date(value) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise ValueError("INVALID_DATE") from exc


def _start(value) -> date:
    return as_date(value) or BEGINNING


def _end(value) -> date:
    return as_date(value) or FAR_FUTURE


def is_undated(period: dict) -> bool:
    return as_date(period.get("effective_from")) is None


def sort_periods(periods: Iterable[dict]) -> list[dict]:
    return sorted(periods, key=lambda p: as_date(p.get("effective_from")) or BEGINNING)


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


def resolve_physical_periods(periods: Iterable[dict], management_periods: Iterable[dict] | None = None) -> list[dict]:
    """起日空白維持空白，代表從最早開始生效。"""
    del management_periods
    out = []
    for p in periods:
        start = as_date(p.get("effective_from"))
        out.append(
            {
                **p,
                "effective_from": start.isoformat() if start else None,
                "effective_to": p.get("effective_to"),
            }
        )
    return out


def check_physical_periods(periods: Iterable[dict], management_periods: Optional[Iterable[dict]] = None) -> None:
    """實體機組起日可空；迄日晚於起日且不可重疊。"""
    del management_periods
    rows = list(periods)
    if not rows:
        return
    ordered = sort_periods(rows)
    prev_end: Optional[date] = None
    undated = 0
    for p in ordered:
        start = as_date(p.get("effective_from"))
        end = as_date(p.get("effective_to"))
        if start is None:
            undated += 1
            if undated > 1:
                raise ValueError("PERIOD_OVERLAP")
            if end is None:
                prev_end = FAR_FUTURE
                continue
            prev_end = end
            continue
        if end is not None and end <= start:
            raise ValueError("PERIOD_RANGE_INVALID")
        if prev_end is not None and start < prev_end:
            raise ValueError("PERIOD_OVERLAP")
        prev_end = end or FAR_FUTURE


def merged_spans(periods: Iterable[dict]) -> list[tuple[date, date]]:
    """把首尾相接的期間合併成連續區段。起日空白從最早開始。"""
    spans: list[tuple[date, date]] = []
    for p in sort_periods(periods):
        start = _start(p.get("effective_from"))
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
        if _start(p.get("effective_from")) <= day < _end(p.get("effective_to")):
            return p.get("status") or "active"
    if any(as_date(p.get("effective_from")) and as_date(p["effective_from"]) > day for p in ordered):
        return "not_online"
    return "retired"


def overlaps_year(periods: Iterable[dict], year: int) -> bool:
    ys, ye = date(year, 1, 1), date(year + 1, 1, 1)
    return any(s < ye and ys < e for s, e in merged_spans(periods))
