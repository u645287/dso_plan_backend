"""大修排程版本控制的純函式：方塊驗證、差異、三方合併、共同祖先。"""
from __future__ import annotations

from collections import deque
from datetime import date
from typing import Iterable, Optional

from repository.periods import as_date, covered

BLOCK_FIELDS = ("unit_id", "start", "end", "outage_mw", "note")


def _mw(value) -> Optional[float]:
    if value is None or value == "":
        return None
    return round(float(value), 2)


def normalize_block(b: dict) -> dict:
    """outage_mw 為空代表整台停機；有值代表只檢修部分容量。"""
    return {
        "block_id": str(b["block_id"]),
        "unit_id": str(b["unit_id"]),
        "start": str(b["start"])[:10],
        "end": str(b["end"])[:10],
        "outage_mw": _mw(b.get("outage_mw")),
        "note": (b.get("note") or "").strip(),
    }


def _min_capacity(start: date, end: date, periods: list[dict]) -> Optional[float]:
    caps = [
        float(p["capacity_mw"])
        for p in periods
        if p.get("capacity_mw") is not None
        and as_date(p["effective_from"]) < end
        and (p.get("effective_to") is None or start < as_date(p["effective_to"]))
    ]
    return min(caps) if caps else None


def by_id(blocks: Iterable[dict]) -> dict[str, dict]:
    return {b["block_id"]: normalize_block(b) for b in blocks}


def sorted_blocks(blocks: Iterable[dict]) -> list[dict]:
    return sorted((normalize_block(b) for b in blocks), key=lambda b: (b["unit_id"], b["start"], b["block_id"]))


def same_blocks(a: Iterable[dict], b: Iterable[dict]) -> bool:
    return by_id(a) == by_id(b)


def validate_blocks(
    blocks: Iterable[dict],
    year: int,
    unit_periods: dict[str, list[dict]],
    exempt: frozenset[str] = frozenset(),
) -> list[dict]:
    """回傳違規清單：每筆含 block_id、code、message。風力、光電、儲能機組不排大修。"""
    issues: list[dict] = []
    ys, ye = date(year, 1, 1), date(year + 1, 1, 1)
    per_unit: dict[str, list[tuple[date, date, str]]] = {}
    seen: set[str] = set()
    for raw in blocks:
        b = normalize_block(raw)
        bid = b["block_id"]
        if bid in seen:
            issues.append({"block_id": bid, "code": "DUPLICATE_ID", "message": "方塊代碼重複"})
            continue
        seen.add(bid)
        try:
            start, end = as_date(b["start"]), as_date(b["end"])
        except ValueError:
            issues.append({"block_id": bid, "code": "BAD_DATE", "message": "日期格式錯誤"})
            continue
        if end <= start:
            issues.append({"block_id": bid, "code": "BAD_RANGE", "message": "迄日必須晚於起日"})
            continue
        if not (start < ye and ys < end):
            issues.append({"block_id": bid, "code": "NO_YEAR_DAY", "message": f"方塊至少要有一天落在 {year} 年"})
        if b["unit_id"] not in unit_periods:
            issues.append({"block_id": bid, "code": "UNKNOWN_UNIT", "message": "機組不存在"})
            continue
        if b["unit_id"] in exempt:
            issues.append({"block_id": bid, "code": "EXEMPT_UNIT", "message": "風力、光電、儲能機組不排大修"})
        if not covered(start, end, unit_periods[b["unit_id"]]):
            issues.append(
                {"block_id": bid, "code": "OUT_OF_PERIOD", "message": "方塊涵蓋了未上線或停用的日期"}
            )
        mw = b["outage_mw"]
        if mw is not None:
            cap = _min_capacity(start, end, unit_periods[b["unit_id"]])
            if mw <= 0:
                issues.append({"block_id": bid, "code": "BAD_MW", "message": "檢修容量必須大於 0"})
            elif cap is not None and mw > cap:
                issues.append(
                    {"block_id": bid, "code": "MW_OVER_CAPACITY", "message": f"檢修容量超過機組容量 {cap:g} MW"}
                )
        per_unit.setdefault(b["unit_id"], []).append((start, end, bid))
    for spans in per_unit.values():
        spans.sort()
        for (s1, e1, id1), (s2, e2, id2) in zip(spans, spans[1:]):
            if s2 < e1:
                for bid in (id1, id2):
                    issues.append({"block_id": bid, "code": "OVERLAP", "message": "同一機組的方塊時間重疊"})
    return issues


def diff_blocks(old: Iterable[dict], new: Iterable[dict]) -> list[dict]:
    """逐方塊列出新增、刪除、修改；修改時列出變動欄位。"""
    a, b = by_id(old), by_id(new)
    out: list[dict] = []
    for bid in sorted(set(a) | set(b), key=lambda k: ((b.get(k) or a.get(k))["unit_id"], (b.get(k) or a.get(k))["start"])):
        before, after = a.get(bid), b.get(bid)
        if before == after:
            continue
        if before is None:
            out.append({"kind": "add", "block_id": bid, "unit_id": after["unit_id"], "before": None, "after": after, "fields": []})
        elif after is None:
            out.append({"kind": "remove", "block_id": bid, "unit_id": before["unit_id"], "before": before, "after": None, "fields": []})
        else:
            fields = [f for f in BLOCK_FIELDS if before[f] != after[f]]
            out.append({"kind": "modify", "block_id": bid, "unit_id": after["unit_id"], "before": before, "after": after, "fields": fields})
    return out


def three_way(base: Iterable[dict], ours: Iterable[dict], theirs: Iterable[dict]) -> tuple[list[dict], list[dict]]:
    """以 base 為共同祖先合併 ours 與 theirs，回傳（合併結果, 衝突）。衝突時暫取 ours。"""
    b, o, t = by_id(base), by_id(ours), by_id(theirs)
    merged: dict[str, dict] = {}
    side: dict[str, str] = {}
    conflicts: list[dict] = []
    for bid in sorted(set(b) | set(o) | set(t)):
        vb, vo, vt = b.get(bid), o.get(bid), t.get(bid)
        if vo == vt:
            pick, who = vo, ("base" if vo == vb else "both")
        elif vo == vb:
            pick, who = vt, "theirs"
        elif vt == vb:
            pick, who = vo, "ours"
        else:
            conflicts.append(
                {"conflict_id": f"block:{bid}", "kind": "block", "block_id": bid, "base": vb, "ours": vo, "theirs": vt}
            )
            pick, who = vo, "ours"
        if pick is not None:
            merged[bid] = pick
            side[bid] = who
    conflicted = {c["block_id"] for c in conflicts}
    per_unit: dict[str, list[dict]] = {}
    for blk in merged.values():
        per_unit.setdefault(blk["unit_id"], []).append(blk)
    for spans in per_unit.values():
        spans.sort(key=lambda x: x["start"])
        for i, x in enumerate(spans):
            for y in spans[i + 1 :]:
                if y["start"] >= x["end"]:
                    break
                if x["block_id"] in conflicted or y["block_id"] in conflicted:
                    continue
                sx, sy = side[x["block_id"]], side[y["block_id"]]
                if sx == "theirs" and sy != "theirs":
                    mine, other = y, x
                elif sy == "theirs" and sx != "theirs":
                    mine, other = x, y
                else:
                    continue
                conflicts.append(
                    {
                        "conflict_id": f"overlap:{mine['block_id']}:{other['block_id']}",
                        "kind": "overlap",
                        "block_id": mine["block_id"],
                        "other_block_id": other["block_id"],
                        "base": None,
                        "ours": mine,
                        "theirs": other,
                    }
                )
    return sorted_blocks(merged.values()), conflicts


def apply_choices(blocks: Iterable[dict], conflicts: list[dict], choices: dict[str, str]) -> list[dict]:
    current = by_id(blocks)
    for c in conflicts:
        choice = choices.get(c["conflict_id"])
        if choice not in ("ours", "theirs"):
            raise ValueError("CONFLICT_UNRESOLVED")
        if c["kind"] == "block":
            pick = c[choice]
            if pick is None:
                current.pop(c["block_id"], None)
            else:
                current[c["block_id"]] = normalize_block(pick)
        else:
            drop = c["other_block_id"] if choice == "ours" else c["block_id"]
            current.pop(drop, None)
    return sorted_blocks(current.values())


def ancestors(graph: dict[str, list[str]], start: str) -> set[str]:
    seen: set[str] = set()
    queue = deque([start])
    while queue:
        cid = queue.popleft()
        if cid in seen:
            continue
        seen.add(cid)
        queue.extend(graph.get(cid, []))
    return seen


def is_ancestor(graph: dict[str, list[str]], maybe_ancestor: str, of: str) -> bool:
    return maybe_ancestor in ancestors(graph, of)


def merge_base(graph: dict[str, list[str]], created: dict[str, str], a: str, b: str) -> Optional[str]:
    common = ancestors(graph, a) & ancestors(graph, b)
    if not common:
        return None
    best = [c for c in common if not any(c != o and c in ancestors(graph, o) for o in common)]
    return max(best, key=lambda c: created.get(c, ""))
