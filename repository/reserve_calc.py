"""大修備轉容量率：依情境與方塊算出全年每日日／夜尖峰。純函式，不讀寫資料庫。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable, Optional

from repository.outage_core import normalize_adjust, normalize_block
from repository.periods import FAR_FUTURE, as_date

_OPEN = object()


def _num(value, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    return round(float(value), 2)


def _uid(value):
    if isinstance(value, bool):
        return value
    try:
        n = int(value)
        return n if n >= 1 else value
    except (TypeError, ValueError):
        return value


def _span(start, end) -> tuple[Optional[date], date]:
    return as_date(start), as_date(end) or FAR_FUTURE


def _peak(
    load: float,
    units_mw: float,
    solar: float,
    wind: float,
    adjustments: list[dict],
    threshold: float,
) -> dict:
    adj_sum = sum(a["mw"] for a in adjustments)
    supply = round(units_mw + solar + wind + adj_sum, 6)
    rate = round((supply - load) / load * 100, 2)
    return {
        "load": load,
        "units_mw": round(units_mw, 6),
        "solar": solar,
        "wind": wind,
        "adjustments": adjustments,
        "supply": supply,
        "rate": rate,
        "threshold": threshold,
        "short": rate < threshold,
    }


def _clip_days(start: date, end: date, year_start: date, year_end: date) -> tuple[int, int]:
    left = max(start, year_start)
    right = min(end, year_end)
    if left >= right:
        return 0, 0
    return (left - year_start).days, (right - year_start).days


def compute(
    year: int,
    scenario: dict,
    blocks: Iterable[dict],
    unit_periods: dict,
    pending: Iterable = (),
    unit_names: Optional[dict] = None,
    adjustments: Optional[Iterable[dict]] = None,
) -> dict:
    """回傳每日日／夜備轉率與全年摘要。負載缺資料的日子 rate 為空。"""
    pending_ids = {_uid(x) for x in pending}
    names = unit_names or {}
    year_start = date(year, 1, 1)
    year_end = date(year + 1, 1, 1)
    n_days = (year_end - year_start).days

    parsed_units: dict = {}
    for key, rows in unit_periods.items():
        uid = _uid(key)
        if uid in pending_ids:
            continue
        periods = []
        for raw in rows or []:
            start, end = _span(raw.get("effective_from"), raw.get("effective_to"))
            if start is None:
                continue
            cap = raw.get("capacity_mw")
            periods.append(
                {
                    "start": start,
                    "end": end,
                    "capacity_mw": None if cap is None else float(cap),
                    "outage_exempt": bool(raw.get("outage_exempt")),
                }
            )
        if not periods or all(p["outage_exempt"] for p in periods):
            continue
        parsed_units[uid] = periods

    demand = []
    for raw in scenario.get("demand") or []:
        start, end = _span(raw.get("effective_from"), raw.get("effective_to"))
        if start is None:
            continue
        demand.append((start, end, raw))
    default_th = _num(scenario.get("default_threshold_pct"), 10.0)

    parsed_adjust = []
    for raw in adjustments or []:
        adj = normalize_adjust(raw)
        start, end = _span(adj["start"], adj["end"])
        if start is None:
            continue
        parsed_adjust.append((start, end, adj))

    by_unit: dict = {}
    for raw in blocks:
        block = normalize_block(raw)
        start, end = _span(block["start"], block["end"])
        if start is None:
            continue
        by_unit.setdefault(_uid(block["unit_id"]), []).append((start, end, block))

    units_mw = [0.0] * n_days
    day_cap: list[dict] = [{} for _ in range(n_days)]
    for uid, periods in parsed_units.items():
        covering = [_OPEN] * n_days
        for period in periods:
            i0, i1 = _clip_days(period["start"], period["end"], year_start, year_end)
            for i in range(i0, i1):
                if covering[i] is _OPEN:
                    covering[i] = period
        for i, period in enumerate(covering):
            if period is _OPEN or period["outage_exempt"] or period["capacity_mw"] is None:
                continue
            cap = period["capacity_mw"]
            day_cap[i][uid] = cap
            units_mw[i] += cap

    outages: list[list[dict]] = [[] for _ in range(n_days)]
    for uid in parsed_units:
        unit_blocks = by_unit.get(uid)
        if not unit_blocks:
            continue
        hit_days = [None] * n_days
        for start, end, block in unit_blocks:
            i0, i1 = _clip_days(start, end, year_start, year_end)
            for i in range(i0, i1):
                if hit_days[i] is None:
                    hit_days[i] = block
        for i, hit in enumerate(hit_days):
            if hit is None:
                continue
            cap = day_cap[i].get(uid)
            if cap is None:
                continue
            if hit["outage_mw"] is None:
                deducted = cap
                full = True
            else:
                deducted = min(cap, float(hit["outage_mw"]))
                full = False
            if deducted <= 0:
                continue
            units_mw[i] -= deducted
            outages[i].append(
                {
                    "unit_id": uid,
                    "unit_name": names.get(uid) or names.get(str(uid)),
                    "capacity_mw": round(cap, 6),
                    "deducted_mw": round(deducted, 6),
                    "full": full,
                }
            )

    demand_by_day: list[Optional[dict]] = [None] * n_days
    for start, end, row in demand:
        i0, i1 = _clip_days(start, end, year_start, year_end)
        for i in range(i0, i1):
            if demand_by_day[i] is None:
                demand_by_day[i] = row

    adj_day: list[list[dict]] = [[] for _ in range(n_days)]
    adj_night: list[list[dict]] = [[] for _ in range(n_days)]
    for start, end, adj in parsed_adjust:
        i0, i1 = _clip_days(start, end, year_start, year_end)
        item_day = {"name": adj.get("name") or "", "mw": _num(adj.get("day_mw"))}
        item_night = {"name": adj.get("name") or "", "mw": _num(adj.get("night_mw"))}
        for i in range(i0, i1):
            adj_day[i].append(item_day)
            adj_night[i].append(item_night)

    days: list[dict] = []
    for i in range(n_days):
        day = year_start + timedelta(days=i)
        iso = day.isoformat()
        available = max(0.0, units_mw[i])
        load_row = demand_by_day[i]
        day_outages = outages[i]
        if load_row is None:
            days.append(
                {
                    "date": iso,
                    "missing": True,
                    "day": None,
                    "night": None,
                    "min_rate": None,
                    "min_peak": None,
                    "short": False,
                    "outages": day_outages,
                    "units_mw": round(available, 6),
                    "threshold": default_th,
                }
            )
            continue
        day_peak = _peak(
            _num(load_row["day_load_mw"]),
            available,
            _num(load_row.get("day_solar_mw")),
            _num(load_row.get("day_wind_mw")),
            adj_day[i],
            default_th,
        )
        night_peak = _peak(
            _num(load_row["night_load_mw"]),
            available,
            _num(load_row.get("night_solar_mw")),
            _num(load_row.get("night_wind_mw")),
            adj_night[i],
            default_th,
        )
        if day_peak["rate"] <= night_peak["rate"]:
            min_rate, min_peak = day_peak["rate"], "day"
        else:
            min_rate, min_peak = night_peak["rate"], "night"
        days.append(
            {
                "date": iso,
                "missing": False,
                "day": day_peak,
                "night": night_peak,
                "min_rate": min_rate,
                "min_peak": min_peak,
                "short": day_peak["short"] or night_peak["short"],
                "outages": day_outages,
                "units_mw": round(available, 6),
                "threshold": default_th,
            }
        )

    rated = [d for d in days if d["min_rate"] is not None]
    lowest = min(rated, key=lambda d: (d["min_rate"], d["date"])) if rated else None
    short_days = [d["date"] for d in days if d["short"]]
    missing_days = [d["date"] for d in days if d["missing"]]
    return {
        "year": year,
        "scenario_id": scenario.get("scenario_id"),
        "scenario_name": scenario.get("name"),
        "days": days,
        "summary": {
            "min_date": lowest["date"] if lowest else None,
            "min_rate": lowest["min_rate"] if lowest else None,
            "min_peak": lowest["min_peak"] if lowest else None,
            "short_days": len(short_days),
            "short_dates": short_days,
            "missing_days": len(missing_days),
        },
    }
