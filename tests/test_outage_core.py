from datetime import date

import pytest

from repository import outage_core as core
from repository.periods import check_periods, covered, derive_status, overlaps_year

P = [
    {"effective_from": "2026-06-01", "effective_to": "2027-01-01", "status": "test", "capacity_mw": 300},
    {"effective_from": "2027-01-01", "effective_to": "2027-07-01", "status": "commercial", "capacity_mw": 500},
    {"effective_from": "2027-09-01", "effective_to": "2027-11-01", "status": "commercial", "capacity_mw": 500},
]
UNITS = {"u1": P, "u2": [{"effective_from": "2020-01-01", "effective_to": None, "status": "commercial"}]}


def blk(bid, start, end, unit="u1", note="", mw=None):
    return {"block_id": bid, "unit_id": unit, "start": start, "end": end, "outage_mw": mw, "note": note}


def test_check_periods_rules():
    check_periods(P)
    with pytest.raises(ValueError, match="PERIOD_OVERLAP"):
        check_periods([{"effective_from": "2027-01-01", "effective_to": None}, {"effective_from": "2028-01-01"}])
    with pytest.raises(ValueError, match="PERIOD_RANGE_INVALID"):
        check_periods([{"effective_from": "2027-01-01", "effective_to": "2027-01-01"}])
    with pytest.raises(ValueError, match="PERIOD_FROM_REQUIRED"):
        check_periods([{"effective_from": "", "effective_to": None}])


def test_derive_status():
    assert derive_status(P, date(2026, 1, 1)) == "not_online"
    assert derive_status(P, date(2026, 7, 1)) == "test"
    assert derive_status(P, date(2027, 3, 1)) == "commercial"
    assert derive_status(P, date(2027, 8, 1)) == "not_online"
    assert derive_status(P, date(2027, 11, 1)) == "retired"


def test_covered_merges_adjacent_periods():
    assert covered(date(2026, 12, 20), date(2027, 1, 10), P)
    assert not covered(date(2027, 6, 20), date(2027, 7, 10), P)
    assert overlaps_year(P, 2027) and not overlaps_year(P, 2025)


def test_validate_blocks():
    ok = [blk("a", "2027-02-01", "2027-03-01"), blk("b", "2027-03-01", "2027-04-01")]
    assert core.validate_blocks(ok, 2027, UNITS) == []
    bad = [
        blk("c", "2027-06-20", "2027-07-10"),
        blk("d", "2027-02-01", "2027-03-01", unit="u2"),
        blk("e", "2027-02-15", "2027-03-15", unit="u2"),
        blk("f", "2028-02-01", "2028-03-01", unit="u2"),
        blk("g", "2027-02-01", "2027-02-01", unit="u2"),
        blk("h", "2027-02-01", "2027-03-01", unit="nope"),
    ]
    codes = {(i["block_id"], i["code"]) for i in core.validate_blocks(bad, 2027, UNITS)}
    assert ("c", "OUT_OF_PERIOD") in codes
    assert ("d", "OVERLAP") in codes and ("e", "OVERLAP") in codes
    assert ("f", "NO_YEAR_DAY") in codes
    assert ("g", "BAD_RANGE") in codes
    assert ("h", "UNKNOWN_UNIT") in codes


def test_exempt_unit_cannot_be_scheduled():
    issues = core.validate_blocks([blk("a", "2027-02-01", "2027-03-01", unit="u2")], 2027, UNITS, frozenset({"u2"}))
    assert [i["code"] for i in issues] == ["EXEMPT_UNIT"]


def test_pending_unit_cannot_be_scheduled():
    issues = core.validate_blocks(
        [blk("a", "2027-02-01", "2027-03-01", unit="u2")],
        2027,
        UNITS,
        pending=frozenset({"u2"}),
    )
    assert [i["code"] for i in issues] == ["REVIEW_PENDING"]


def test_out_of_scope_unit_cannot_be_scheduled():
    issues = core.validate_blocks(
        [blk("a", "2027-02-01", "2027-03-01", unit="u2")],
        2027,
        UNITS,
        out_of_scope=frozenset({"u2"}),
    )
    assert [i["code"] for i in issues] == ["OUT_OF_SCOPE"]


def test_partial_outage_capacity():
    ok = [blk("a", "2027-02-01", "2027-03-01", mw=150)]
    assert core.validate_blocks(ok, 2027, UNITS) == []
    over = [blk("b", "2026-12-20", "2027-01-10", mw=400)]
    assert [i["code"] for i in core.validate_blocks(over, 2027, UNITS)] == ["MW_OVER_CAPACITY"]
    old = [blk("a", "2027-02-01", "2027-03-01")]
    changes = core.diff_blocks(old, ok)
    assert changes[0]["fields"] == ["outage_mw"]


def test_diff_reports_fields():
    old = [blk("a", "2027-02-01", "2027-03-01"), blk("b", "2027-04-01", "2027-05-01")]
    new = [blk("a", "2027-02-05", "2027-03-01", note="延後"), blk("c", "2027-08-01", "2027-08-10", unit="u2")]
    changes = {c["block_id"]: c for c in core.diff_blocks(old, new)}
    assert changes["a"]["kind"] == "modify" and changes["a"]["fields"] == ["start", "note"]
    assert changes["b"]["kind"] == "remove"
    assert changes["c"]["kind"] == "add"


def test_three_way_clean_merge():
    base = [blk("a", "2027-02-01", "2027-03-01")]
    ours = [blk("a", "2027-02-01", "2027-03-10")]
    theirs = base + [blk("b", "2027-05-01", "2027-05-20")]
    merged, conflicts = core.three_way(base, ours, theirs)
    assert conflicts == []
    assert {b["block_id"]: b["end"] for b in merged} == {"a": "2027-03-10", "b": "2027-05-20"}


def test_three_way_same_block_conflict_and_resolve():
    base = [blk("a", "2027-02-01", "2027-03-01")]
    ours = [blk("a", "2027-02-10", "2027-03-01")]
    theirs = [blk("a", "2027-02-20", "2027-03-01")]
    merged, conflicts = core.three_way(base, ours, theirs)
    assert [c["kind"] for c in conflicts] == ["block"]
    resolved = core.apply_choices(merged, conflicts, {conflicts[0]["conflict_id"]: "theirs"})
    assert resolved[0]["start"] == "2027-02-20"
    with pytest.raises(ValueError, match="CONFLICT_UNRESOLVED"):
        core.apply_choices(merged, conflicts, {})


def test_three_way_delete_vs_modify_conflict():
    base = [blk("a", "2027-02-01", "2027-03-01")]
    merged, conflicts = core.three_way(base, [], [blk("a", "2027-02-01", "2027-04-01")])
    assert conflicts[0]["ours"] is None
    resolved = core.apply_choices(merged, conflicts, {conflicts[0]["conflict_id"]: "ours"})
    assert resolved == []


def test_three_way_overlap_is_conflict():
    base: list[dict] = []
    ours = [blk("a", "2027-02-01", "2027-03-01")]
    theirs = [blk("b", "2027-02-15", "2027-03-15")]
    merged, conflicts = core.three_way(base, ours, theirs)
    assert [c["kind"] for c in conflicts] == ["overlap"]
    resolved = core.apply_choices(merged, conflicts, {conflicts[0]["conflict_id"]: "ours"})
    assert [b["block_id"] for b in resolved] == ["a"]


def test_merge_base_and_ancestry():
    graph = {"r": [], "a": ["r"], "b": ["a"], "c": ["a"], "m": ["b", "c"]}
    created = {"r": "1", "a": "2", "b": "3", "c": "4", "m": "5"}
    assert core.merge_base(graph, created, "b", "c") == "a"
    assert core.is_ancestor(graph, "a", "m")
    assert not core.is_ancestor(graph, "m", "a")
