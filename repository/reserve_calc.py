"""大修備轉容量率：依情境與方塊算出全年每日日／夜尖峰。純函式，不讀寫資料庫。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable, Optional

from repository.outage_core import normalize_adjust, normalize_block
from repository.periods import FAR_FUTURE, as_date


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


def _cover(day: date, periods: Iterable[dict]) -> Optional[dict]:
    for p in periods:
        start = as_date(p["effective_from"])
        end = as_date(p.get("effective_to")) or FAR_FUTURE
        if start is not None and start <= day < end:
            return p
    return None


def _peak(
    load: float,
    units_mw: float,
    solar: float,
    wind: float,
    adjustments: list[dict],
    threshold: float,
) -> dict:
    adj_sum = sum(a["mw"] for a in adjustments)
    supply = round(units_mw + solar + wind + adj_sum, 2)
    rate = round((supply - load) / load * 100, 2)
    return {
        "load": load,
        "units_mw": round(units_mw, 2),
        "solar": solar,
        "wind": wind,
        "adjustments": adjustments,
        "supply": supply,
        "rate": rate,
        "threshold": threshold,
        "short": rate < threshold,
    }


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
    periods_by_unit = {_uid(k): v for k, v in unit_periods.items()}
    demand = list(scenario.get("demand") or [])
    default_th = _num(scenario.get("default_threshold_pct"), 10.0)
    adjust_blocks = [normalize_adjust(a) for a in (adjustments or [])]

    by_unit: dict = {}
    for raw in blocks:
        b = normalize_block(raw)
        by_unit.setdefault(_uid(b["unit_id"]), []).append(b)

    days: list[dict] = []
    cursor = date(year, 1, 1)
    last = date(year + 1, 1, 1)
    while cursor < last:
        days.append(
            _one_day(
                cursor,
                demand,
                default_th,
                adjust_blocks,
                periods_by_unit,
                pending_ids,
                by_unit,
                names,
            )
        )
        cursor += timedelta(days=1)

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


def _one_day(
    day: date,
    demand: list[dict],
    threshold: float,
    adjustments: list[dict],
    unit_periods: dict,
    pending_ids: set,
    by_unit: dict,
    names: dict,
) -> dict:
    iso = day.isoformat()

    units_mw = 0.0
    outages: list[dict] = []
    for unit_id, periods in unit_periods.items():
        if unit_id in pending_ids:
            continue
        covering = _cover(day, periods)
        if covering is None or covering.get("outage_exempt"):
            continue
        cap = covering.get("capacity_mw")
        if cap is None:
            continue
        cap = float(cap)
        deducted = 0.0
        full = False
        for b in by_unit.get(unit_id, []):
            start, end = as_date(b["start"]), as_date(b["end"])
            if start is None or end is None or not (start <= day < end):
                continue
            if b["outage_mw"] is None:
                deducted = cap
                full = True
            else:
                deducted = min(cap, float(b["outage_mw"]))
            break
        available = max(0.0, cap - deducted)
        units_mw += available
        if deducted > 0:
            outages.append(
                {
                    "unit_id": unit_id,
                    "unit_name": names.get(unit_id) or names.get(str(unit_id)),
                    "capacity_mw": round(cap, 2),
                    "deducted_mw": round(deducted, 2),
                    "full": full,
                }
            )

    adj_day = []
    adj_night = []
    for adj in adjustments:
        start, end = as_date(adj["start"]), as_date(adj["end"])
        if start is None or end is None or not (start <= day < end):
            continue
        adj_day.append({"name": adj.get("name") or "", "mw": _num(adj.get("day_mw"))})
        adj_night.append({"name": adj.get("name") or "", "mw": _num(adj.get("night_mw"))})

    load_row = _cover(day, demand)
    if load_row is None:
        return {
            "date": iso,
            "missing": True,
            "day": None,
            "night": None,
            "min_rate": None,
            "min_peak": None,
            "short": False,
            "outages": outages,
            "units_mw": round(units_mw, 2),
            "threshold": threshold,
        }

    day_peak = _peak(
        _num(load_row["day_load_mw"]),
        units_mw,
        _num(load_row.get("day_solar_mw")),
        _num(load_row.get("day_wind_mw")),
        adj_day,
        threshold,
    )
    night_peak = _peak(
        _num(load_row["night_load_mw"]),
        units_mw,
        _num(load_row.get("night_solar_mw")),
        _num(load_row.get("night_wind_mw")),
        adj_night,
        threshold,
    )
    if day_peak["rate"] <= night_peak["rate"]:
        min_rate, min_peak = day_peak["rate"], "day"
    else:
        min_rate, min_peak = night_peak["rate"], "night"
    return {
        "date": iso,
        "missing": False,
        "day": day_peak,
        "night": night_peak,
        "min_rate": min_rate,
        "min_peak": min_peak,
        "short": day_peak["short"] or night_peak["short"],
        "outages": outages,
        "units_mw": round(units_mw, 2),
        "threshold": threshold,
    }
