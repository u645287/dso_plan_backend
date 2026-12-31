"""大修排程版本控制的純函式：方塊驗證、差異、三方合併、共同祖先。"""
from __future__ import annotations

from collections import deque
from datetime import date
from typing import Iterable, Optional

from repository.periods import as_date, covered

BLOCK_FIELDS = ("unit_id", "start", "end", "outage_mw", "note")
ADJUST_FIELDS = ("name", "start", "end", "day_mw", "night_mw", "note")


def _mw(value) -> Optional[float]:
    if value is None or value == "":
        return None
    return round(float(value), 6)


def _unit_id(value):
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.isdigit() and int(text) >= 1:
        return int(text)
    return text


def normalize_block(b: dict) -> dict:
    """outage_mw 為空代表整台停機；有值代表只檢修部分容量。"""
    return {
        "block_id": str(b["block_id"]),
        "unit_id": _unit_id(b["unit_id"]),
        "start": str(b["start"])[:10],
        "end": str(b["end"])[:10],
        "outage_mw": _mw(b.get("outage_mw")),
        "note": (b.get("note") or "").strip(),
    }


def _hits_exempt(start: date, end: date, periods: list[dict]) -> bool:
    for p in periods:
        if not p.get("outage_exempt"):
            continue
        p_start = as_date(p.get("effective_from"))
        if p_start and p_start < end and (p.get("effective_to") is None or start < as_date(p["effective_to"])):
            return True
    return False


def _min_capacity(start: date, end: date, periods: list[dict]) -> Optional[float]:
    caps = [
        float(p["capacity_mw"])
        for p in periods
        if p.get("capacity_mw") is not None
        and as_date(p.get("effective_from")) is not None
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
    pending: frozenset[str] = frozenset(),
    out_of_scope: frozenset[str] = frozenset(),
) -> list[dict]:
    """回傳違規清單：每筆含 block_id、code、message。大修只排自有電廠；風力、光電、儲能不排。"""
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
        if b["unit_id"] in out_of_scope:
            issues.append({"block_id": bid, "code": "OUT_OF_SCOPE", "message": "大修排程只安排自有電廠機組"})
        if b["unit_id"] in exempt or _hits_exempt(start, end, unit_periods[b["unit_id"]]):
            issues.append({"block_id": bid, "code": "EXEMPT_UNIT", "message": "風力、光電、儲能機組不排大修"})
        if b["unit_id"] in pending:
            issues.append({"block_id": bid, "code": "REVIEW_PENDING", "message": "待確認機組尚未開放排大修"})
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
                    {"block_id": bid, "code": "MW_OVER_CAPACITY", "message": "檢修容量超過機組容量 " + f"{cap:.6f}".rstrip("0").rstrip(".") + " MW"}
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
        if c.get("kind") not in ("block", "overlap"):
            continue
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


def _signed_mw(value) -> float:
    if value is None or value == "":
        return 0.0
    return round(float(value), 2)


def normalize_adjust(a: dict) -> dict:
    return {
        "adj_id": str(a["adj_id"]),
        "name": (a.get("name") or "").strip(),
        "start": str(a["start"])[:10],
        "end": str(a["end"])[:10],
        "day_mw": _signed_mw(a.get("day_mw")),
        "night_mw": _signed_mw(a.get("night_mw")),
        "note": (a.get("note") or "").strip(),
    }


def adjust_by_id(items: Iterable[dict]) -> dict[str, dict]:
    return {a["adj_id"]: normalize_adjust(a) for a in items}


def sorted_adjustments(items: Iterable[dict]) -> list[dict]:
    return sorted((normalize_adjust(a) for a in items), key=lambda a: (a["name"], a["start"], a["adj_id"]))


def same_adjustments(a: Iterable[dict], b: Iterable[dict]) -> bool:
    return adjust_by_id(a) == adjust_by_id(b)


def validate_adjustments(items: Iterable[dict], year: int) -> list[dict]:
    """回傳違規清單：每筆含 adj_id、code、message。同一名稱的方塊不可重疊。"""
    issues: list[dict] = []
    ys, ye = date(year, 1, 1), date(year + 1, 1, 1)
    per_name: dict[str, list[tuple[date, date, str]]] = {}
    seen: set[str] = set()
    for raw in items:
        a = normalize_adjust(raw)
        aid = a["adj_id"]
        if aid in seen:
            issues.append({"adj_id": aid, "code": "DUPLICATE_ID", "message": "調整項代碼重複"})
            continue
        seen.add(aid)
        if not a["name"]:
            issues.append({"adj_id": aid, "code": "NAME_REQUIRED", "message": "調整項名稱不可空白"})
        try:
            start, end = as_date(a["start"]), as_date(a["end"])
        except ValueError:
            issues.append({"adj_id": aid, "code": "BAD_DATE", "message": "日期格式錯誤"})
            continue
        if end <= start:
            issues.append({"adj_id": aid, "code": "BAD_RANGE", "message": "迄日必須晚於起日"})
            continue
        if not (start < ye and ys < end):
            issues.append({"adj_id": aid, "code": "NO_YEAR_DAY", "message": f"調整項至少要有一天落在 {year} 年"})
        per_name.setdefault(a["name"], []).append((start, end, aid))
    for spans in per_name.values():
        spans.sort()
        for (s1, e1, id1), (s2, e2, id2) in zip(spans, spans[1:]):
            if s2 < e1:
                for aid in (id1, id2):
                    issues.append({"adj_id": aid, "code": "OVERLAP", "message": "同一名稱的調整項時間重疊"})
    return issues


def diff_adjustments(old: Iterable[dict], new: Iterable[dict]) -> list[dict]:
    a, b = adjust_by_id(old), adjust_by_id(new)
    out: list[dict] = []
    for aid in sorted(set(a) | set(b), key=lambda k: ((b.get(k) or a.get(k))["name"], (b.get(k) or a.get(k))["start"])):
        before, after = a.get(aid), b.get(aid)
        if before == after:
            continue
        name = (after or before)["name"]
        if before is None:
            out.append({"kind": "add", "adj_id": aid, "name": name, "before": None, "after": after, "fields": []})
        elif after is None:
            out.append({"kind": "remove", "adj_id": aid, "name": name, "before": before, "after": None, "fields": []})
        else:
            fields = [f for f in ADJUST_FIELDS if before[f] != after[f]]
            out.append({"kind": "modify", "adj_id": aid, "name": name, "before": before, "after": after, "fields": fields})
    return out


def three_way_adjustments(
    base: Iterable[dict], ours: Iterable[dict], theirs: Iterable[dict]
) -> tuple[list[dict], list[dict]]:
    """以 base 為共同祖先合併調整項，回傳（合併結果, 衝突）。衝突時暫取 ours。"""
    b, o, t = adjust_by_id(base), adjust_by_id(ours), adjust_by_id(theirs)
    merged: dict[str, dict] = {}
    side: dict[str, str] = {}
    conflicts: list[dict] = []
    for aid in sorted(set(b) | set(o) | set(t)):
        vb, vo, vt = b.get(aid), o.get(aid), t.get(aid)
        if vo == vt:
            pick, who = vo, ("base" if vo == vb else "both")
        elif vo == vb:
            pick, who = vt, "theirs"
        elif vt == vb:
            pick, who = vo, "ours"
        else:
            conflicts.append(
                {"conflict_id": f"adjust:{aid}", "kind": "adjust", "adj_id": aid, "base": vb, "ours": vo, "theirs": vt}
            )
            pick, who = vo, "ours"
        if pick is not None:
            merged[aid] = pick
            side[aid] = who
    conflicted = {c["adj_id"] for c in conflicts}
    per_name: dict[str, list[dict]] = {}
    for item in merged.values():
        per_name.setdefault(item["name"], []).append(item)
    for spans in per_name.values():
        spans.sort(key=lambda x: x["start"])
        for i, x in enumerate(spans):
            for y in spans[i + 1 :]:
                if y["start"] >= x["end"]:
                    break
                if x["adj_id"] in conflicted or y["adj_id"] in conflicted:
                    continue
                sx, sy = side[x["adj_id"]], side[y["adj_id"]]
                if sx == "theirs" and sy != "theirs":
                    mine, other = y, x
                elif sy == "theirs" and sx != "theirs":
                    mine, other = x, y
                else:
                    continue
                conflicts.append(
                    {
                        "conflict_id": f"adjust_overlap:{mine['adj_id']}:{other['adj_id']}",
                        "kind": "adjust_overlap",
                        "adj_id": mine["adj_id"],
                        "other_adj_id": other["adj_id"],
                        "base": None,
                        "ours": mine,
                        "theirs": other,
                    }
                )
    return sorted_adjustments(merged.values()), conflicts


def apply_adjust_choices(items: Iterable[dict], conflicts: list[dict], choices: dict[str, str]) -> list[dict]:
    current = adjust_by_id(items)
    for c in conflicts:
        if c.get("kind") not in ("adjust", "adjust_overlap"):
            continue
        choice = choices.get(c["conflict_id"])
        if choice not in ("ours", "theirs"):
            raise ValueError("CONFLICT_UNRESOLVED")
        if c["kind"] == "adjust":
            pick = c[choice]
            if pick is None:
                current.pop(c["adj_id"], None)
            else:
                current[c["adj_id"]] = normalize_adjust(pick)
        else:
            drop = c["other_adj_id"] if choice == "ours" else c["adj_id"]
            current.pop(drop, None)
    return sorted_adjustments(current.values())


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
