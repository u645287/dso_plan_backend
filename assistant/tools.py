"""助理可呼叫的白名單工具。全部唯讀；送給模型前依權限過濾，執行前再檢查一次。
propose_* 只驗證並產生變更預覽或表單草稿，實際寫入由使用者在畫面確認或到表單儲存後以本人 JWT 呼叫既有 API。"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from assistant import contract
from assistant import help as help_docs
from config import get_settings
from repository import admin_rbac, admin_users, api_keys, home, menu, outage_vcs, power_units
from repository import assistant_queries as q
from repository import assistant_sql as sqlq
from repository import outage_core as core
from repository import reserve_scenario as reserve
from repository.periods import FAR_FUTURE, as_date, check_periods, covered, overlaps_year
from schemas.power_schemas import FuelBody, PlantBody, UnitBody

SENSITIVE_KEYS = frozenset(
    {"password_hash", "key_hash", "token", "token_hash", "raw_key", "api_key", "secret", "refresh_token", "jti"}
)
STATUS_LABELS = {"commercial": "商轉", "test": "測試", "not_online": "尚未上線", "retired": "已除役", "active": "生效"}
KIND_LABELS = {"add": "新增", "remove": "刪除", "modify": "修改"}


class Args(BaseModel):
    model_config = ConfigDict(extra="ignore")


class NoArgs(Args):
    pass


@dataclass
class ToolContext:
    user: dict
    today: date
    user_texts: tuple[str, ...] = ()

    @property
    def permissions(self) -> set[str]:
        return set(self.user.get("permissions") or [])


@dataclass
class ToolOutput:
    data: dict
    rows: Optional[list[dict]] = None
    columns: Optional[list[tuple[str, str]]] = None
    link: Optional[dict] = None
    card_title: Optional[str] = None
    proposal: Optional[dict] = None


Handler = Callable[[Any, ToolContext], Awaitable[ToolOutput]]


@dataclass
class Tool:
    name: str
    title: str
    description: str
    permission: Optional[str]
    args: type[Args]
    handler: Handler
    form_draft: bool = False
    form_subjects: tuple[str, ...] = ()

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": _flat_schema(self.args)},
        }


def _flat_schema(model: type[BaseModel]) -> dict:
    """把 pydantic schema 壓平成小模型好讀的形式：去掉 title、把 Optional 的 anyOf 收成單一型別。"""
    raw = model.model_json_schema()
    props: dict[str, dict] = {}
    for name, spec in (raw.get("properties") or {}).items():
        spec = dict(spec)
        if "anyOf" in spec:
            choice = next((s for s in spec.pop("anyOf") if s.get("type") != "null"), {"type": "string"})
            spec.update(choice)
        spec.pop("title", None)
        if spec.get("default") is None:
            spec.pop("default", None)
        props[name] = spec
    return {"type": "object", "properties": props, "required": list(raw.get("required") or [])}


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _scrub(v)
            for k, v in value.items()
            if k not in SENSITIVE_KEYS and not k.endswith("_hash")
        }
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "__float__") and not isinstance(value, (int, float, bool)):
        return float(value)
    return value


def _match(text: Optional[str], *fields: Optional[str]) -> bool:
    if not text:
        return True
    needle = text.strip().lower()
    return any(needle in (f or "").lower() for f in fields)


def _day(value: Optional[str], fallback: date) -> date:
    if not value:
        return fallback
    if contract.is_placeholder(value):
        raise ToolFailure("PLACEHOLDER", "日期請用使用者說出的 YYYY-MM-DD，不可填範例字", missing=["日期"])
    try:
        return date.fromisoformat(value[:10])
    except ValueError as extra:
        raise ToolFailure("INVALID_ARGS", "日期請用 YYYY-MM-DD") from extra


# ---------- 所有登入者 ----------


async def _today_overview(_args: NoArgs, ctx: ToolContext) -> ToolOutput:
    perms = ctx.permissions
    data: dict = {"today": ctx.today.isoformat(), "user_name": ctx.user.get("user_name")}
    if "power.outage.view" in perms:
        data["outage_years"] = await home.aoutage_years()
    if "power.unit.manage" in perms:
        data["units"] = await home.aunit_counts(ctx.today)
    if perms & {"admin.users", "admin.api_keys"}:
        data["admin"] = await home.aadmin_counts("admin.users" in perms, "admin.api_keys" in perms)
    if "data.view" in perms:
        data["data_section"] = "資料課發電資料功能尚在規劃，目前沒有可查的資料"
    if "admin" in data:
        data["admin_notes"] = {k: v for k, v in _ADMIN_NOTES.items() if k in data["admin"]}
    return ToolOutput(data)


_ADMIN_NOTES = {
    "active_users": "啟用中的帳號數（不是目前在線人數）",
    "role_count": "角色數",
    "active_api_keys": "目前有效（未撤銷且在效期內）的 API KEY 數",
}


async def _my_profile(_args: NoArgs, ctx: ToolContext) -> ToolOutput:
    u = ctx.user
    return ToolOutput(
        {
            "account": u.get("account"),
            "user_name": u.get("user_name"),
            "role_code": u.get("role_code"),
            "role_name": u.get("role_name"),
            "permissions": sorted(ctx.permissions),
        }
    )


def _flatten_menu(nodes: list[dict], trail: tuple[str, ...] = ()) -> list[dict]:
    out = []
    for n in nodes:
        path = (*trail, n["menu_name"])
        if n.get("path"):
            out.append({"name": " › ".join(path), "path": n["path"]})
        out.extend(_flatten_menu(n.get("children") or [], path))
    return out


async def _my_pages(_args: NoArgs, ctx: ToolContext) -> ToolOutput:
    pages = _flatten_menu(await menu.alist_menus_for_permissions(sorted(ctx.permissions), ctx.user.get("role_code")))
    return ToolOutput({"page_count": len(pages)}, rows=pages, columns=[("name", "頁面"), ("path", "路徑")], card_title="可進入的頁面")


class HelpArgs(Args):
    query: str = Field(description="要查的操作問題關鍵字，例如「合併到 main」「新增機組」「重設密碼」")


class SchemaArgs(Args):
    view: Optional[str] = Field(None, description="只看某一個檢視名稱；省略則列出你能查的全部檢視")


async def _describe_schema(args: SchemaArgs, ctx: ToolContext) -> ToolOutput:
    views = sqlq.describe_for(ctx.permissions)
    if args.view:
        needle = args.view.strip().lower()
        views = [v for v in views if v["name"] == needle or needle in v["name"] or needle in v["title"]]
        if not views:
            raise ToolFailure("NOT_FOUND", f"找不到你能查的檢視「{args.view}」", next="lookup")
    if not views:
        raise ToolFailure("SQL_NO_VIEW", "你目前沒有可查的資料檢視。", next="ask_user")
    compact = [
        {
            "name": v["name"],
            "title": v["title"],
            "note": v["note"],
            "columns": [c["name"] for c in v["columns"]],
        }
        for v in views
    ]
    rows = [{"name": v["name"], "title": v["title"], "note": v["note"]} for v in compact]
    return ToolOutput(
        {
            "view_count": len(compact),
            "views": compact,
            "note": "只能對這些檢視寫 SELECT。常見清單問題優先用具名查詢工具。",
        },
        rows=rows,
        columns=[("name", "檢視"), ("title", "名稱"), ("note", "說明")],
        card_title="可查檢視",
    )


class SqlArgs(Args):
    sql: str = Field(description="一句唯讀 SELECT 或 WITH，只能使用 describe_schema 列出的檢視")


async def _run_readonly_sql(args: SqlArgs, ctx: ToolContext) -> ToolOutput:
    if not sqlq.describe_for(ctx.permissions):
        raise ToolFailure("SQL_NO_VIEW", "你目前沒有可查的資料檢視。", next="ask_user")
    try:
        result = await sqlq.arun_readonly(args.sql, ctx.permissions)
    except ValueError as extra:
        code = str(extra)
        if code == "SQL_DENIED":
            raise ToolFailure(code, "這句查詢用到你沒有權限的檢視。", next="ask_user") from extra
        if code == "SQL_EMPTY":
            raise ToolFailure(code, "請提供一句 SELECT。", next="ask_user") from extra
        if code == "SQL_FORBIDDEN":
            raise ToolFailure(code, "這句 SQL 不被允許。只能查已授權檢視的單句 SELECT。", next="lookup") from extra
        if code == "SQL_ERROR":
            detail = getattr(extra, "detail", "") or "查詢失敗"
            raise ToolFailure(code, f"SQL 執行失敗：{detail}。請依 describe_schema 重寫。", next="lookup") from extra
        raise
    rows = result["rows"]
    columns = [(k, k) for k in (rows[0].keys() if rows else [])]
    return ToolOutput(
        {"views": result["views"], "row_count": result["row_count"], "note": "這是唯讀查詢結果。"},
        rows=rows,
        columns=columns or None,
        card_title="查詢結果",
    )


async def _search_help(args: HelpArgs, ctx: ToolContext) -> ToolOutput:
    hits = help_docs.search(args.query, ctx.permissions)
    data: dict = {"hits": [{"title": h["title"], "path": h["path"], "content": h["content"]} for h in hits]}
    locked = help_docs.restricted(args.query, ctx.permissions, help_docs.best_score(args.query, hits))
    if locked:
        data["restricted"] = locked
        data["restricted_note"] = "這些說明需要使用者沒有的權限；若問題問的是它們，請說明使用者沒有該權限，不可自行描述步驟或頁面。"
    if not hits:
        data["note"] = "說明裡沒有符合的項目，不可自行補充步驟或頁面名稱。"
    return ToolOutput(
        data,
        link={"path": hits[0]["path"], "label": hits[0]["title"]} if hits and hits[0]["path"] else None,
    )


# ---------- 電廠機組 ----------


async def _list_fuels(_args: NoArgs, _ctx: ToolContext) -> ToolOutput:
    rows = [
        {
            "fuel_code": f["fuel_code"],
            "fuel_name": f["fuel_name"],
            "category": f["category"],
            "outage_exempt": "不排大修" if f["outage_exempt"] else "需排大修",
            "unit_count": f["unit_count"],
        }
        for f in await power_units.alist_fuels()
    ]
    return ToolOutput(
        {"fuel_count": len(rows)},
        rows=rows,
        columns=[("fuel_name", "燃料"), ("category", "類別"), ("outage_exempt", "大修"), ("unit_count", "機組數")],
        link={"path": "/power/units", "label": "電廠機組管理"},
        card_title="燃料",
    )


class PlantArgs(Args):
    on_date: Optional[str] = Field(None, description="判斷狀態的日期 YYYY-MM-DD，預設今天")


async def _list_plants(args: PlantArgs, ctx: ToolContext) -> ToolOutput:
    day = _day(args.on_date, ctx.today)
    rows = []
    for p in await power_units.alist_plants():
        status = q.unit_status_on(p["periods"], day)
        rows.append(
            {
                "plant_code": p["plant_code"],
                "plant_name": p["plant_name"],
                "ownership": p["ownership"],
                "unit_count": p["unit_count"],
                "status": "營運中" if status == "active" else STATUS_LABELS.get(status, status),
            }
        )
    return ToolOutput(
        {"on_date": day.isoformat(), "plant_count": len(rows)},
        rows=rows,
        columns=[("plant_name", "電廠"), ("ownership", "權屬"), ("unit_count", "機組數"), ("status", "狀態")],
        link={"path": "/power/units", "label": "電廠機組管理"},
        card_title="電廠",
    )


class UnitArgs(Args):
    plant: Optional[str] = Field(None, description="電廠名稱或代碼關鍵字")
    fuel: Optional[str] = Field(None, description="燃料名稱關鍵字，例如 燃煤、燃氣、核能")
    unit: Optional[str] = Field(None, description="機組名稱或代碼關鍵字")
    status: Optional[Literal["commercial", "test", "not_online", "retired"]] = Field(
        None, description="只看某狀態：commercial 商轉、test 測試、not_online 尚未上線、retired 已除役"
    )
    on_date: Optional[str] = Field(None, description="判斷狀態與容量的日期 YYYY-MM-DD，預設今天")


def _sum_physical_capacity(unit: dict, day: date) -> Optional[float]:
    total = 0.0
    found = False
    for pu in unit.get("physical_units") or []:
        cap = q.capacity_on(pu.get("periods") or [], day)
        if cap is not None:
            total += cap
            found = True
    return round(total, 2) if found else None


async def _list_units(args: UnitArgs, ctx: ToolContext) -> ToolOutput:
    day = _day(args.on_date, ctx.today)
    rows = []
    for u in await power_units.alist_units():
        if not _match(args.plant, u["plant_name"], u["plant_code"]):
            continue
        fuel_names = [u.get("primary_fuel_name"), u.get("secondary_fuel_name")]
        for period in u.get("periods") or []:
            fuel_names.extend([period.get("primary_fuel_name"), period.get("secondary_fuel_name")])
        if not _match(args.fuel, *fuel_names):
            continue
        if not _match(args.unit, u["unit_name"], u["unit_code"]):
            continue
        status = q.unit_status_on(u["periods"], day)
        if args.status and status != args.status:
            continue
        on_day = next(
            (
                p
                for p in u.get("periods") or []
                if date.fromisoformat(str(p["effective_from"])[:10]) <= day
                and (not p.get("effective_to") or day < date.fromisoformat(str(p["effective_to"])[:10]))
            ),
            None,
        )
        rows.append(
            {
                "plant_name": u["plant_name"],
                "unit_code": u["unit_code"],
                "unit_name": u["unit_name"],
                "primary_fuel": (on_day or {}).get("primary_fuel_name") or u.get("primary_fuel_name"),
                "secondary_fuel": (on_day or {}).get("secondary_fuel_name") or u.get("secondary_fuel_name"),
                "status": STATUS_LABELS.get(status, status),
                "capacity_mw": u.get("capacity_mw")
                if day == ctx.today
                else _sum_physical_capacity(u, day),
            }
        )
    by_status: dict[str, int] = {}
    total_mw = 0.0
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
        total_mw += r["capacity_mw"] or 0
    return ToolOutput(
        {"on_date": day.isoformat(), "unit_count": len(rows), "count_by_status": by_status, "total_capacity_mw": round(total_mw, 2)},
        rows=rows,
        columns=[
            ("plant_name", "電廠"),
            ("unit_name", "機組"),
            ("primary_fuel", "主燃料"),
            ("status", "狀態"),
            ("capacity_mw", "容量 MW"),
        ],
        link={"path": "/power/units", "label": "電廠機組管理"},
        card_title="機組",
    )


# ---------- 大修排程 ----------


class YearArgs(Args):
    year: int = Field(description="計畫年度（西元），例如 2027", ge=2000, le=2100)


def _outage_link(year: int, history: bool = False) -> dict:
    path = "/power/outage/history" if history else "/power/outage"
    return {"path": f"{path}?year={year}", "label": f"{year} {'版本管控' if history else '排程作業'}"}


async def _outage_years(_args: NoArgs, _ctx: ToolContext) -> ToolOutput:
    rows = [
        {"plan_year": r["plan_year"], "title": r["title"], "commit_count": int(r["commit_count"]), "created_by": r["created_by"]}
        for r in await outage_vcs.alist_repos()
    ]
    return ToolOutput(
        {"year_count": len(rows), "years": [r["plan_year"] for r in rows]},
        rows=rows,
        columns=[("plan_year", "年度"), ("commit_count", "版本數"), ("created_by", "建立者")],
        link={"path": "/power/outage", "label": "大修排程"},
        card_title="大修排程年度",
    )


class LogArgs(YearArgs):
    limit: int = Field(10, description="最多列幾筆版本，預設 10", ge=1, le=50)


async def _outage_log(args: LogArgs, _ctx: ToolContext) -> ToolOutput:
    rows = await q.acommit_list(args.year, args.limit)
    for r in rows:
        r["refs"] = "、".join(r["refs"])
    return ToolOutput(
        {"year": args.year, "listed": len(rows)},
        rows=rows,
        columns=[("short_id", "版本"), ("created_at", "時間"), ("author", "作者"), ("message", "說明"), ("refs", "分支／標籤")],
        link=_outage_link(args.year, history=True),
        card_title=f"{args.year} 版本紀錄",
    )


def _change_rows(changes: list[dict], units: dict[str, dict]) -> list[dict]:
    rows = []
    for c in changes:
        before, after = c.get("before") or {}, c.get("after") or {}
        if c.get("adj_id"):
            rows.append(
                {
                    "kind": KIND_LABELS.get(c["kind"], c["kind"]),
                    "plant_name": "調整項",
                    "unit_name": c.get("name") or (after or before).get("name") or c["adj_id"],
                    "before": f"{before['start']}～{before['end']}" if before else "",
                    "after": f"{after['start']}～{after['end']}" if after else "",
                    "fields": "、".join(c.get("fields") or []),
                }
            )
            continue
        u = units.get(c["unit_id"]) or {}
        rows.append(
            {
                "kind": KIND_LABELS.get(c["kind"], c["kind"]),
                "plant_name": u.get("plant_name"),
                "unit_name": u.get("unit_name") or c["unit_id"],
                "before": f"{before['start']}～{before['end']}" if before else "",
                "after": f"{after['start']}～{after['end']}" if after else "",
                "fields": "、".join(c.get("fields") or []),
            }
        )
    return rows


_CHANGE_COLUMNS = [("kind", "異動"), ("plant_name", "電廠"), ("unit_name", "機組"), ("before", "原期間"), ("after", "新期間")]


class CommitArgs(YearArgs):
    commit: str = Field(description="版本：分支名、標籤名，或 commit 流水號")


async def _outage_commit(args: CommitArgs, _ctx: ToolContext) -> ToolOutput:
    found = await q.aresolve_ref(args.year, args.commit)
    if found is None:
        raise ToolFailure("COMMIT_NOT_FOUND", f"{args.year} 年找不到版本「{args.commit}」")
    detail = await outage_vcs.acommit_detail(args.year, found["commit_id"])
    names = await q.aaccount_names()
    rows = _change_rows((detail.get("changes") or []) + (detail.get("adjust_changes") or []), await q.aunit_catalog())
    return ToolOutput(
        {
            "year": args.year,
            "commit_id": detail["commit_id"],
            "message": detail["message"],
            "author": names.get(detail["author"], detail["author"]),
            "created_at": detail["created_at"],
            "block_count": len(detail["blocks"]),
            "adjust_count": len(detail.get("adjustments") or []),
            "change_count": len(rows),
            "issue_count": len(detail["issues"]),
        },
        rows=rows,
        columns=_CHANGE_COLUMNS,
        link=_outage_link(args.year, history=True),
        card_title=f"版本 {detail['commit_id']} 的變更",
    )


class DiffArgs(YearArgs):
    a: str = Field(description="比較的舊版本：分支名、標籤名或 commit 流水號")
    b: str = Field(description="比較的新版本：分支名、標籤名或 commit 流水號")


async def _outage_diff(args: DiffArgs, _ctx: ToolContext) -> ToolOutput:
    a = await q.aresolve_ref(args.year, args.a)
    b = await q.aresolve_ref(args.year, args.b)
    missing = [name for name, found in ((args.a, a), (args.b, b)) if found is None]
    if missing:
        raise ToolFailure("COMMIT_NOT_FOUND", f"{args.year} 年找不到版本：{'、'.join(missing)}")
    result = await outage_vcs.adiff(args.year, a["commit_id"], b["commit_id"])
    rows = _change_rows((result.get("changes") or []) + (result.get("adjust_changes") or []), await q.aunit_catalog())
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    return ToolOutput(
        {"year": args.year, "a": args.a, "b": args.b, "change_count": len(rows), "count_by_kind": counts},
        rows=rows,
        columns=_CHANGE_COLUMNS,
        link=_outage_link(args.year, history=True),
        card_title=f"{args.a} → {args.b} 差異",
    )


async def _outage_refs(args: YearArgs, _ctx: ToolContext) -> ToolOutput:
    refs = await outage_vcs.alist_refs(args.year)
    rows = [
        {
            "type": "分支" if r["ref_type"] == "branch" else "標籤",
            "name": r["name"],
            "commit": r["commit_id"],
            "updated_by": r["updated_by"],
            "updated_at": r["updated_at"],
        }
        for r in refs["branches"] + refs["tags"]
    ]
    return ToolOutput(
        {"year": args.year, "branch_count": len(refs["branches"]), "tag_count": len(refs["tags"])},
        rows=rows,
        columns=[("type", "類型"), ("name", "名稱"), ("commit", "版本"), ("updated_by", "更新者"), ("updated_at", "更新時間")],
        link=_outage_link(args.year, history=True),
        card_title=f"{args.year} 分支與標籤",
    )


class BlockArgs(YearArgs):
    ref: str = Field("main", description="哪個版本，預設 main；可填分支名、標籤名或 commit 流水號")
    unit: Optional[str] = Field(None, description="機組或電廠名稱關鍵字")
    date_from: Optional[str] = Field(None, description="只看與此日（含）之後重疊的方塊，YYYY-MM-DD")
    date_to: Optional[str] = Field(None, description="只看與此日（不含）之前重疊的方塊，YYYY-MM-DD")


async def _outage_blocks(args: BlockArgs, _ctx: ToolContext) -> ToolOutput:
    found = await q.aresolve_ref(args.year, args.ref)
    if found is None:
        raise ToolFailure("COMMIT_NOT_FOUND", f"{args.year} 年找不到版本「{args.ref}」")
    units = await q.aunit_catalog()
    lo = _day(args.date_from, date(args.year, 1, 1))
    hi = _day(args.date_to, date(args.year + 1, 1, 1))
    rows = []
    total_mw = 0.0
    for b in found["blocks"]:
        start, end = date.fromisoformat(b["start"]), date.fromisoformat(b["end"])
        if not (start < hi and lo < end):
            continue
        u = units.get(b["unit_id"]) or {}
        if not _match(args.unit, u.get("unit_name"), u.get("unit_code"), u.get("plant_name")):
            continue
        mw = b["outage_mw"] if b["outage_mw"] is not None else q.capacity_on(u.get("periods") or [], start)
        total_mw += mw or 0
        rows.append(
            {
                "plant_name": u.get("plant_name"),
                "unit_name": u.get("unit_name") or b["unit_id"],
                "fuel": u.get("fuel_name"),
                "start": b["start"],
                "end_exclusive": b["end"],
                "days": (end - start).days,
                "outage_mw": mw,
                "partial": b["outage_mw"] is not None,
                "note": b["note"],
            }
        )
    return ToolOutput(
        {
            "year": args.year,
            "ref": args.ref,
            "commit_id": found["commit_id"],
            "range": f"{lo.isoformat()}～{hi.isoformat()}（迄日不含）",
            "block_count": len(rows),
            "unit_count": len({(r["plant_name"], r["unit_name"]) for r in rows}),
            "sum_outage_mw": round(total_mw, 2),
            "note": "end_exclusive 為迄日不含；partial=true 代表只檢修部分容量",
        },
        rows=rows,
        columns=[("plant_name", "電廠"), ("unit_name", "機組"), ("start", "起日"), ("end_exclusive", "迄日(不含)"), ("days", "天數"), ("outage_mw", "檢修 MW")],
        link=_outage_link(args.year),
        card_title=f"{args.year} {args.ref} 大修方塊",
    )


async def _outage_units(args: YearArgs, _ctx: ToolContext) -> ToolOutput:
    units = await outage_vcs.aunits_for_year(args.year)
    rows = [
        {
            "plant_name": u["plant_name"],
            "unit_name": u["unit_name"],
            "fuel": u["primary_fuel_name"],
            "schedulable": "需排大修" if u["schedulable"] else ("不排大修" if u["in_year"] else "該年未上線"),
        }
        for u in units
        if overlaps_year(u["periods"], args.year)
    ]
    return ToolOutput(
        {"year": args.year, "unit_count": len(rows), "schedulable_count": sum(1 for u in units if u["schedulable"])},
        rows=rows,
        columns=[("plant_name", "電廠"), ("unit_name", "機組"), ("fuel", "燃料"), ("schedulable", "大修")],
        link=_outage_link(args.year),
        card_title=f"{args.year} 年度機組",
    )


class ReserveArgs(YearArgs):
    scenario: Optional[str] = Field(None, description="情境名稱或流水號；省略則用該年第一個情境")
    date_from: Optional[str] = Field(None, description="只看此日（含）之後，YYYY-MM-DD")
    date_to: Optional[str] = Field(None, description="只看此日（不含）之前，YYYY-MM-DD")
    ref: str = Field("main", description="哪個版本，預設 main；可填分支名、標籤名或 commit 流水號")


async def _outage_reserve(args: ReserveArgs, _ctx: ToolContext) -> ToolOutput:
    found = await reserve.afind_scenario(args.year, args.scenario or "")
    if found is None:
        known = [s["name"] for s in await reserve.alist_scenarios(args.year)]
        if not (args.scenario or "").strip() and not known:
            return ToolOutput(
                {"year": args.year, "message": "這個年度還沒有需求情境，請先在排程作業頁建立。"},
                link=_outage_link(args.year),
            )
        hint = f"；已有情境：{'、'.join(known)}" if known else "；這個年度還沒有需求情境"
        raise ToolFailure("SCENARIO_NOT_FOUND", f"{args.year} 年找不到情境「{args.scenario or ''}」{hint}")
    commit = await q.aresolve_ref(args.year, args.ref)
    if commit is None:
        raise ToolFailure("COMMIT_NOT_FOUND", f"{args.year} 年找不到版本「{args.ref}」")
    result = await reserve.acompute(args.year, found["scenario_id"], commit_id=commit["commit_id"])
    lo = _day(args.date_from, date(args.year, 1, 1))
    hi = _day(args.date_to, date(args.year + 1, 1, 1))
    rows = []
    for d in result["days"]:
        day = date.fromisoformat(d["date"])
        if not (lo <= day < hi):
            continue
        rows.append(
            {
                "date": d["date"],
                "day_rate": None if d["missing"] else d["day"]["rate"],
                "night_rate": None if d["missing"] else d["night"]["rate"],
                "min_rate": d["min_rate"],
                "threshold": d["threshold"],
                "short": "不足" if d["short"] else ("缺資料" if d["missing"] else ""),
                "units_mw": d["units_mw"],
            }
        )
    summary = result["summary"]
    return ToolOutput(
        {
            "year": args.year,
            "scenario": found["name"],
            "ref": args.ref,
            "commit_id": commit["commit_id"],
            "min_date": summary["min_date"],
            "min_rate": summary["min_rate"],
            "min_peak": "夜尖峰" if summary["min_peak"] == "night" else ("日尖峰" if summary["min_peak"] else None),
            "short_days": summary["short_days"],
            "missing_days": summary["missing_days"],
            "note": "備轉率＝(供電能力−尖峰負載)/尖峰負載，單位%。計算用指定版本的已提交方塊與調整項，不含未 commit 的工作區。",
        },
        rows=rows,
        columns=[
            ("date", "日期"),
            ("day_rate", "日尖峰%"),
            ("night_rate", "夜尖峰%"),
            ("min_rate", "較低%"),
            ("threshold", "門檻%"),
            ("short", "狀態"),
            ("units_mw", "機組可用MW"),
        ],
        link=_outage_link(args.year),
        card_title=f"{args.year} {found['name']} 備轉容量率",
    )


async def _my_workspace(args: YearArgs, ctx: ToolContext) -> ToolOutput:
    ws = await q.amy_workspace(args.year, ctx.user["user_id"])
    if ws is None:
        return ToolOutput({"year": args.year, "opened": False, "message": "你還沒有開啟這個年度的工作區"}, link=_outage_link(args.year))
    rows = _change_rows(ws.pop("changes"), await q.aunit_catalog())
    return ToolOutput(
        {"year": args.year, "opened": True, **ws, "uncommitted_changes": len(rows)},
        rows=rows,
        columns=_CHANGE_COLUMNS,
        link=_outage_link(args.year),
        card_title="我的工作區未提交變更",
    )


# ---------- 變更預覽（不寫入） ----------

CONFIRM_NOTE = "這只是預覽，尚未修改任何資料；使用者在畫面按「確認」後才會生效。回答時說「已產生預覽」，不可說已新增、已修改或已排好。"
FORM_NOTE = "已準備預設表單，尚未寫入任何資料。回答時請使用者按「前往填寫」到表單補齊後儲存，不可追問細目，也不可說已新增。"
_UNITS_LINK = {"path": "/power/units", "label": "電廠機組管理"}
_OWNERSHIP = {"own": "自有", "ipp": "民營"}
_CLEAR = {"無", "none", "null", "清除", "移除", "-"}


_LOOKUP_HINT = {
    "機組": "請用機組清單或年度機組工具重查",
    "電廠": "請用電廠清單工具重查",
    "燃料": "請用燃料清單工具重查",
    "主燃料": "請用燃料清單工具重查",
    "次燃料": "請用燃料清單工具重查",
}


def _option_names(items: list[dict], fields: tuple[str, ...], limit: int = 10) -> list[str]:
    names = []
    for item in items[:limit]:
        names.append(str(item.get(fields[-1]) or item.get(fields[0]) or ""))
    return [n for n in names if n]


def _pick(items: list[dict], text: Optional[str], fields: tuple[str, ...], what: str) -> dict:
    """依代碼或名稱找唯一一筆：先比完全相同，再比包含；找不到或不只一筆就請模型改問使用者。"""
    if not text or not text.strip():
        raise ToolFailure("MISSING_FIELDS", f"請指定{what}", missing=[what])
    needle = text.strip().lower()
    exact = [i for i in items if any((i.get(f) or "").lower() == needle for f in fields)]
    if len(exact) == 1:
        return exact[0]
    hits = exact or [i for i in items if any(needle in (i.get(f) or "").lower() for f in fields)]
    if len(hits) == 1:
        return hits[0]
    pool = hits or items
    options = _option_names(pool, fields)
    total = len(pool)
    listed = "、".join(options) if options else "（無）"
    incomplete = f"；共 {total} 筆，只列前 {len(options)} 筆，清單不完整" if total > len(options) else f"；共 {total} 筆"
    hint = _LOOKUP_HINT.get(what, "請用對應清單工具重查")
    if not hits:
        raise ToolFailure(
            "NOT_FOUND",
            f"找不到{what}「{text}」；現有：{listed}{incomplete}。{hint}，不可把這份名單當成全部。",
            next="lookup",
            options=options,
            total=total,
        )
    raise ToolFailure(
        "AMBIGUOUS",
        f"{what}「{text}」符合不只一筆：{listed}{incomplete}，請使用者指定",
        options=options,
        total=total,
    )


def _validate(model: type[BaseModel], body: dict) -> dict:
    try:
        return model.model_validate(body).model_dump()
    except ValidationError as exc:
        detail = "；".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        raise ToolFailure("INVALID_ARGS", f"欄位不符規則：{detail}") from exc


def _diff_rows(fields: list[tuple[str, Any, Any]]) -> list[dict]:
    show = lambda v: "—" if v in (None, "") else (str(v) if not isinstance(v, bool) else ("是" if v else "否"))  # noqa: E731
    return [{"label": label, "before": show(a), "after": show(b)} for label, a, b in fields if a != b]


def _periods_text(periods: list[dict], with_unit: bool, fuel_name: Optional[dict] = None) -> str:
    parts = []
    for p in sorted(periods, key=lambda x: x["effective_from"]):
        span = f"{p['effective_from']}～{p.get('effective_to') or '持續'}"
        if with_unit:
            span += f" {STATUS_LABELS.get(p.get('status'), p.get('status') or '')}".rstrip()
            if p.get("capacity_mw") is not None:
                span += f" {float(p['capacity_mw']):g} MW"
            if fuel_name and p.get("primary_fuel_id"):
                span += f" {fuel_name.get(p['primary_fuel_id'], '')}"
                if p.get("secondary_fuel_id"):
                    span += f"／{fuel_name.get(p['secondary_fuel_id'], '')}"
        parts.append(span)
    return "；".join(parts)


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def _proposal(
    kind: str,
    title: str,
    method: str,
    endpoint: str,
    body: dict,
    diff: list[dict],
    goto: dict,
    form: dict,
    form_only: bool = False,
) -> dict:
    if not diff and not form_only:
        raise ToolFailure("NO_CHANGE", "內容和現在一樣，不需要修改")
    return {
        "proposal_id": str(uuid.uuid4()),
        "kind": kind,
        "title": title,
        "method": method,
        "endpoint": endpoint,
        "body": _jsonable(body),
        "diff": _jsonable(diff),
        "goto": goto,
        "form": _jsonable(form),
        "form_only": form_only,
        "status": "pending",
        "result_message": None,
    }


def _proposal_output(p: dict) -> ToolOutput:
    return ToolOutput(
        {
            "proposal": p["title"],
            "changes": p["diff"],
            "note": FORM_NOTE if p.get("form_only") else CONFIRM_NOTE,
        },
        link=p["goto"],
        proposal=p,
    )


def _code_ok(value: Optional[str], what: str) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", text):
        raise ToolFailure("INVALID_ARGS", f"{what}只能用英數、底線或連字號，最長 32 字")
    return text


class PlantProposeArgs(Args):
    action: Literal["create", "update"] = Field(description="create 新增電廠；update 修改既有電廠")
    plant: Optional[str] = Field(None, description="update 時要修改的電廠名稱或代碼")
    plant_code: Optional[str] = Field(None, description="電廠代碼（英數、底線、連字號）；新增時有講才填，沒講就留空")
    plant_name: Optional[str] = Field(None, description="電廠名稱；新增時有講才填，沒講就留空")
    ownership: Optional[Literal["own", "ipp"]] = Field(None, description="own 自有、ipp 民營，新增預設 own")
    sort_order: Optional[int] = Field(None, description="排序")
    effective_from: Optional[str] = Field(None, description="新增時的生效起日 YYYY-MM-DD，預設今天")


async def _propose_plant(args: PlantProposeArgs, ctx: ToolContext) -> ToolOutput:
    plants = await power_units.alist_plants()
    current = _pick(plants, args.plant, ("plant_code", "plant_name"), "電廠") if args.action == "update" else None
    if current is None:
        code = _code_ok(args.plant_code, "電廠代碼")
        name = str(args.plant_name or "").strip() or None
        body = {
            "plant_code": code or "",
            "plant_name": name or "",
            "ownership": args.ownership or "own",
            "sort_order": args.sort_order if args.sort_order is not None else 0,
            "periods": [{"effective_from": _day(args.effective_from, ctx.today).isoformat(), "effective_to": None}],
        }
        if code:
            taken = [p for p in plants if p["plant_code"] == code]
            if taken:
                raise ToolFailure("PLANT_EXISTS", f"電廠代碼 {code} 已被「{taken[0]['plant_name']}」使用")
        diff = _diff_rows(
            [
                ("代碼", None, body["plant_code"] or None),
                ("名稱", None, body["plant_name"] or None),
                ("所屬", None, _OWNERSHIP[body["ownership"]]),
                ("排序", None, body["sort_order"]),
                ("生效期間", None, _periods_text(body["periods"], False)),
            ]
        )
        title = f"新增電廠「{name}」" if name else "新增電廠"
        return _proposal_output(
            _proposal(
                "plant.create",
                title,
                "POST",
                "/power/plants",
                body,
                diff,
                _UNITS_LINK,
                {"page": "units", "tab": "plants", "dialog": "plant", "id": None, "values": body},
                form_only=True,
            )
        )
    base = current
    body = {
        "plant_code": args.plant_code or base["plant_code"],
        "plant_name": args.plant_name or base["plant_name"],
        "ownership": args.ownership or base["ownership"],
        "sort_order": args.sort_order if args.sort_order is not None else base["sort_order"],
        "periods": [{"effective_from": p["effective_from"], "effective_to": p.get("effective_to")} for p in base["periods"]],
    }
    body = _validate(PlantBody, body)
    taken = [p for p in plants if p["plant_code"] == body["plant_code"] and p is not current]
    if taken:
        raise ToolFailure("PLANT_EXISTS", f"電廠代碼 {body['plant_code']} 已被「{taken[0]['plant_name']}」使用")
    diff = _diff_rows(
        [
            ("代碼", current.get("plant_code"), body["plant_code"]),
            ("名稱", current.get("plant_name"), body["plant_name"]),
            ("所屬", _OWNERSHIP.get(current.get("ownership")), _OWNERSHIP[body["ownership"]]),
            ("排序", current.get("sort_order"), body["sort_order"]),
            ("生效期間", _periods_text(current.get("periods") or [], False) or None, _periods_text(body["periods"], False)),
        ]
    )
    pid = current["plant_id"]
    return _proposal_output(
        _proposal(
            "plant.update",
            f"修改電廠「{body['plant_name']}」",
            "PATCH",
            f"/power/plants/{pid}",
            body,
            diff,
            _UNITS_LINK,
            {"page": "units", "tab": "plants", "dialog": "plant", "id": pid, "values": body},
        )
    )


class UnitProposeArgs(Args):
    action: Literal["create", "update"] = Field(description="create 新增機組；update 修改既有機組")
    unit: Optional[str] = Field(None, description="update 時要修改的機組名稱或代碼")
    plant: Optional[str] = Field(None, description="所屬電廠名稱或代碼；新增時有講才填，沒講就留空")
    unit_code: Optional[str] = Field(None, description="機組代碼（英數、底線、連字號）；新增時有講才填，沒講就留空")
    unit_name: Optional[str] = Field(None, description="機組名稱；新增時有講才填，沒講就留空")
    primary_fuel: Optional[str] = Field(None, description="主燃料名稱或代碼；新增時有講才填，沒講就留空")
    secondary_fuel: Optional[str] = Field(None, description="次燃料名稱或代碼；填「無」代表清除")
    sort_order: Optional[int] = Field(None, description="排序")
    capacity_mw: Optional[float] = Field(None, description="容量 MW；修改時代表從 effective_from 起的新容量")
    status: Optional[Literal["test", "commercial"]] = Field(None, description="test 測試、commercial 商轉，新增預設 commercial")
    effective_from: Optional[str] = Field(None, description="新容量或狀態的生效起日 YYYY-MM-DD，預設今天")


def _period_body(period: dict, **overrides) -> dict:
    body = {
        "effective_from": period["effective_from"],
        "effective_to": period.get("effective_to"),
        "status": period["status"],
        "capacity_mw": period.get("capacity_mw"),
        "primary_fuel_id": period.get("primary_fuel_id"),
        "secondary_fuel_id": period.get("secondary_fuel_id"),
    }
    body.update(overrides)
    return body


def _split_periods(
    periods: list[dict],
    start: date,
    status: Optional[str],
    capacity: Optional[float],
    primary_fuel_id: Optional[str] = None,
    secondary_fuel_id: Optional[str] = None,
    fuel_set: bool = False,
) -> list[dict]:
    """從 start 起換成新的狀態、容量或燃料：切開涵蓋 start 的那一段，之後已有期間時不自動處理。"""
    out: list[dict] = []
    covering: Optional[dict] = None
    for p in sorted(periods, key=lambda x: x["effective_from"]):
        s, e = as_date(p["effective_from"]), as_date(p.get("effective_to")) or FAR_FUTURE
        if s > start:
            raise ToolFailure("PERIOD_AFTER", f"{p['effective_from']} 起已另有生效期間，請到表單調整期間")
        if s <= start < e:
            covering = p
            if s < start:
                out.append(_period_body(p, effective_to=start.isoformat()))
            continue
        out.append(_period_body(p))
    if covering is None and not (status and capacity and (primary_fuel_id or fuel_set)):
        raise ToolFailure("NO_PERIOD", f"{start.isoformat()} 沒有生效中的期間，請同時提供狀態、容量與主燃料")
    if covering is None and not primary_fuel_id:
        raise ToolFailure("NO_PERIOD", f"{start.isoformat()} 沒有生效中的期間，請同時提供狀態、容量與主燃料")
    out.append(
        {
            "effective_from": start.isoformat(),
            "effective_to": covering.get("effective_to") if covering else None,
            "status": status or (covering["status"] if covering else "commercial"),
            "capacity_mw": capacity if capacity is not None else covering["capacity_mw"],
            "primary_fuel_id": primary_fuel_id or covering["primary_fuel_id"],
            "secondary_fuel_id": secondary_fuel_id if fuel_set else (covering.get("secondary_fuel_id") if covering else None),
        }
    )
    return sorted(out, key=lambda x: x["effective_from"])


async def _propose_unit(args: UnitProposeArgs, ctx: ToolContext) -> ToolOutput:
    units = await power_units.alist_units()
    plants = await power_units.alist_plants()
    fuels = await power_units.alist_fuels()
    current = _pick(units, args.unit, ("unit_code", "unit_name"), "機組") if args.action == "update" else None
    plant = _pick(plants, args.plant, ("plant_code", "plant_name"), "電廠") if args.plant else None
    primary = _pick(fuels, args.primary_fuel, ("fuel_code", "fuel_name"), "主燃料") if args.primary_fuel else None
    secondary: Optional[dict] = None
    clear_secondary = bool(args.secondary_fuel) and args.secondary_fuel.strip().lower() in _CLEAR
    if args.secondary_fuel and not clear_secondary:
        secondary = _pick(fuels, args.secondary_fuel, ("fuel_code", "fuel_name"), "次燃料")
    if current is None:
        if args.capacity_mw is not None and not (0 < args.capacity_mw <= 100000):
            raise ToolFailure("INVALID_ARGS", "容量必須大於 0")
        code = _code_ok(args.unit_code, "機組代碼")
        name = str(args.unit_name or "").strip() or None
        if code:
            taken = [u for u in units if u["unit_code"] == code]
            if taken:
                raise ToolFailure("UNIT_EXISTS", f"機組代碼 {code} 已被「{taken[0]['unit_name']}」使用")
        start = _day(args.effective_from, ctx.today)
        period = {
            "effective_from": start.isoformat(),
            "effective_to": None,
            "status": args.status or "commercial",
            "capacity_mw": None,
            "primary_fuel_id": primary["fuel_id"] if primary else None,
            "secondary_fuel_id": secondary["fuel_id"] if secondary else None,
        }
        if period["secondary_fuel_id"] and period["secondary_fuel_id"] == period["primary_fuel_id"]:
            raise ToolFailure("SECONDARY_SAME_AS_PRIMARY", "次燃料不可與主燃料相同")
        body = {
            "plant_id": plant["plant_id"] if plant else None,
            "unit_code": code or "",
            "unit_name": name or "",
            "ownership": "own",
            "review_pending": False,
            "review_note": None,
            "sort_order": args.sort_order if args.sort_order is not None else 0,
            "elec_ids": [],
            "tech_type_id": None,
            "periods": [period],
        }
        fuel_name = {f["fuel_id"]: f["fuel_name"] for f in fuels}
        diff = _diff_rows(
            [
                ("電廠", None, plant["plant_name"] if plant else None),
                ("代碼", None, body["unit_code"] or None),
                ("名稱", None, body["unit_name"] or None),
                ("排序", None, body["sort_order"]),
                ("生效期間", None, _periods_text(body["periods"], True, fuel_name)),
            ]
        )
        title = f"新增機組「{name}」" if name else "新增機組"
        return _proposal_output(
            _proposal(
                "unit.create",
                title,
                "POST",
                "/power/units",
                body,
                diff,
                _UNITS_LINK,
                {"page": "units", "tab": "units", "dialog": "unit", "id": None, "values": body},
                form_only=True,
            )
        )
    base = current
    periods = [_period_body(p) for p in base.get("periods") or []]
    start = _day(args.effective_from, ctx.today)
    covering = next(
        (
            p
            for p in periods
            if as_date(p["effective_from"]) <= start and start < (as_date(p.get("effective_to")) or FAR_FUTURE)
        ),
        None,
    )
    fuel_set = bool(args.secondary_fuel) or primary is not None
    primary_id = primary["fuel_id"] if primary else (covering or {}).get("primary_fuel_id") or base.get("primary_fuel_id")
    secondary_id = None if clear_secondary else (secondary["fuel_id"] if secondary else (covering or {}).get("secondary_fuel_id"))
    if args.capacity_mw is not None or args.status or fuel_set:
        periods = _split_periods(
            periods,
            start,
            args.status,
            args.capacity_mw,
            primary_id,
            secondary_id,
            fuel_set=fuel_set or bool(secondary_id),
        )
    body = {
        "plant_id": plant["plant_id"] if plant else base.get("plant_id"),
        "unit_code": args.unit_code or base.get("unit_code"),
        "unit_name": args.unit_name or base.get("unit_name"),
        "ownership": base.get("ownership") or "own",
        "review_pending": bool(base.get("review_pending")),
        "review_note": base.get("review_note"),
        "sort_order": args.sort_order if args.sort_order is not None else base.get("sort_order", 0),
        "elec_ids": list(base.get("elec_ids") or []),
        "tech_type_id": base.get("tech_type_id"),
        "periods": periods,
    }
    if not body["unit_code"] or not body["unit_name"]:
        raise ToolFailure("INVALID_ARGS", "機組需要代碼與名稱，請向使用者確認")
    if any(not p.get("primary_fuel_id") for p in body["periods"]):
        raise ToolFailure("INVALID_ARGS", "每段生效期間都要有主燃料，請向使用者確認")
    body = _validate(UnitBody, body)
    if any(p.get("secondary_fuel_id") == p.get("primary_fuel_id") for p in body["periods"]):
        raise ToolFailure("SECONDARY_SAME_AS_PRIMARY", "次燃料不可與主燃料相同")
    taken = [u for u in units if u["unit_code"] == body["unit_code"] and u is not current]
    if taken:
        raise ToolFailure("UNIT_EXISTS", f"機組代碼 {body['unit_code']} 已被「{taken[0]['unit_name']}」使用")
    try:
        check_periods(body["periods"])
    except ValueError as exc:
        raise ToolFailure(str(exc), "生效期間不合規則（起日必填、迄日晚於起日、不可重疊）") from exc
    target_plant = next(p for p in plants if p["plant_id"] == body["plant_id"])
    for p in body["periods"]:
        if not covered(as_date(p["effective_from"]), as_date(p.get("effective_to")) or FAR_FUTURE, target_plant["periods"]):
            raise ToolFailure("UNIT_OUT_OF_PLANT", f"機組生效期間必須落在{target_plant['plant_name']}的生效期間內")
    fuel_name = {f["fuel_id"]: f["fuel_name"] for f in fuels}
    plant_name = {p["plant_id"]: p["plant_name"] for p in plants}
    diff = _diff_rows(
        [
            ("電廠", plant_name.get(base.get("plant_id")), plant_name[body["plant_id"]]),
            ("代碼", base.get("unit_code"), body["unit_code"]),
            ("名稱", base.get("unit_name"), body["unit_name"]),
            ("排序", base.get("sort_order"), body["sort_order"]),
            (
                "生效期間",
                _periods_text(base.get("periods") or [], True, fuel_name) or None,
                _periods_text(body["periods"], True, fuel_name),
            ),
        ]
    )
    uid = current["unit_id"]
    return _proposal_output(
        _proposal(
            "unit.update",
            f"修改機組「{body['unit_name']}」",
            "PATCH",
            f"/power/units/{uid}",
            body,
            diff,
            _UNITS_LINK,
            {"page": "units", "tab": "units", "dialog": "unit", "id": uid, "values": body},
        )
    )


class FuelProposeArgs(Args):
    action: Literal["create", "update"] = Field(description="create 新增燃料；update 修改既有燃料")
    fuel: Optional[str] = Field(None, description="update 時要修改的燃料名稱或代碼")
    fuel_code: Optional[str] = Field(None, description="燃料代碼（英文小寫開頭），新增時必填，建立後不可改")
    fuel_name: Optional[str] = Field(None, description="燃料名稱，新增時必填")
    category: Optional[str] = Field(None, description="類別，例如 火力、再生能源，新增時必填")
    stack_order: Optional[int] = Field(None, description="堆疊順序")
    outage_exempt: Optional[bool] = Field(None, description="true 代表此燃料的機組不排大修（風力、光電、儲能）")
    light_color: Optional[str] = Field(None, description="淺色主題顏色 #RRGGBB")
    dark_color: Optional[str] = Field(None, description="深色主題顏色 #RRGGBB")


_FUEL_DEFAULTS = {
    "fuel_code": None, "fuel_name": None, "category": None, "stack_order": 0, "outage_exempt": False,
    "light_color": "#888888", "dark_color": "#AAAAAA", "light_opacity": 100, "dark_opacity": 100, "hatched": False,
}


async def _propose_fuel(args: FuelProposeArgs, _ctx: ToolContext) -> ToolOutput:
    fuels = await power_units.alist_fuels()
    current = _pick(fuels, args.fuel, ("fuel_code", "fuel_name"), "燃料") if args.action == "update" else None
    base = {k: (current or {}).get(k, v) for k, v in _FUEL_DEFAULTS.items()}
    given = args.model_dump(exclude_none=True, exclude={"action", "fuel"})
    if current is not None:
        given.pop("fuel_code", None)
    body = {**base, **given}
    if not body["fuel_code"] or not body["fuel_name"] or not body["category"]:
        raise ToolFailure("INVALID_ARGS", "新增燃料需要代碼、名稱與類別，請向使用者確認")
    body = _validate(FuelBody, body)
    body["light_color"], body["dark_color"] = body["light_color"].upper(), body["dark_color"].upper()
    if current is None and any(f["fuel_code"] == body["fuel_code"] for f in fuels):
        raise ToolFailure("FUEL_EXISTS", f"燃料代碼 {body['fuel_code']} 已存在")
    before = current or {}
    diff = _diff_rows(
        [
            ("代碼", before.get("fuel_code"), body["fuel_code"]),
            ("名稱", before.get("fuel_name"), body["fuel_name"]),
            ("類別", before.get("category"), body["category"]),
            ("堆疊順序", before.get("stack_order"), body["stack_order"]),
            ("不排大修", before.get("outage_exempt"), body["outage_exempt"]),
            ("淺色", before.get("light_color"), body["light_color"]),
            ("深色", before.get("dark_color"), body["dark_color"]),
        ]
    )
    fid = current["fuel_id"] if current else None
    return _proposal_output(
        _proposal(
            "fuel.update" if current else "fuel.create",
            f"{'修改' if current else '新增'}燃料「{body['fuel_name']}」",
            "PATCH" if current else "POST",
            f"/power/fuels/{fid}" if fid else "/power/fuels",
            body,
            diff,
            _UNITS_LINK,
            {"page": "units", "tab": "fuels", "dialog": "fuel", "id": fid, "values": body},
        )
    )


class OutageProposeArgs(YearArgs):
    action: Literal["add", "move", "delete"] = Field(description="add 新增大修方塊；move 改既有方塊的起訖日；delete 刪除既有方塊")
    unit: str = Field(description="機組名稱或代碼")
    start: Optional[str] = Field(None, description="add／move：新的起日 YYYY-MM-DD（含）")
    end: Optional[str] = Field(None, description="add／move：新的迄日 YYYY-MM-DD（不含）")
    block_start: Optional[str] = Field(None, description="move／delete：要改的那個方塊目前的起日；該機組只有一個方塊時可省略")
    outage_mw: Optional[float] = Field(None, description="只檢修部分容量時填 MW；整台停機不填")
    note: Optional[str] = Field(None, description="方塊備註")
    branch: Optional[str] = Field(None, description="使用者指定的分支；主分支請填 main。沒講就省略，工具會改目前工作區")


async def _wanted_branch(args: OutageProposeArgs, ctx: ToolContext) -> Optional[str]:
    named = contract.normalize_branch(args.branch)
    if named:
        return named
    if not ctx.user_texts:
        return None
    refs = await outage_vcs.alist_refs(args.year)
    names = [r["name"] for r in refs.get("branches") or []]
    hit = [n for n in names if contract.branch_mentioned(ctx.user_texts, n)]
    if contract.branch_mentioned(ctx.user_texts, "main") and "main" in names and "main" not in hit:
        hit.append("main")
    uniq = list(dict.fromkeys(hit))
    return uniq[0] if len(uniq) == 1 else None


async def _propose_outage(args: OutageProposeArgs, ctx: ToolContext) -> ToolOutput:
    ws = await q.aworkspace_draft(args.year, ctx.user["user_id"])
    if ws["branch"] is None:
        raise ToolFailure("DETACHED_READONLY", "你的工作區目前是唯讀檢視（不在分支上），請先切到分支", next="open_page")
    if ws["merging"] or ws["conflict_count"]:
        raise ToolFailure("MERGE_IN_PROGRESS", "你的工作區正在合併或還有衝突，請先到排程頁處理", next="open_page")
    wanted = await _wanted_branch(args, ctx)
    if wanted and wanted != ws["branch"]:
        raise ToolFailure(
            "BRANCH_MISMATCH",
            f"你要改的是「{wanted}」，但目前工作區在「{ws['branch']}」。請先到排程作業頁切換分支，助理不能代為切換。",
            next="open_page",
            options=[ws["branch"], wanted],
        )
    if ws["branch"] == "main" and "power.outage.approve" not in ctx.permissions:
        raise ToolFailure("APPROVE_REQUIRED", "你的工作區在 main 分支，修改 main 需要核定權限；請先在排程頁建立或切換到自己的分支", next="open_page")
    units = await outage_vcs.aunits_for_year(args.year)
    unit = _pick(units, args.unit, ("unit_code", "unit_name", "virtual_unit_code", "virtual_unit_name"), "機組")
    if not unit["schedulable"]:
        reason = (
            "該年沒有上線"
            if not unit["in_year"]
            else "尚待確認"
            if unit.get("review_pending")
            else "主燃料設定為不排大修"
        )
        raise ToolFailure("NOT_SCHEDULABLE", f"{unit['unit_name']} 在 {args.year} 年不能排大修（{reason}）")
    blocks = [dict(b) for b in ws["blocks"]]
    mine = sorted((b for b in blocks if b["unit_id"] == unit["unit_id"]), key=lambda b: b["start"])
    target: Optional[dict] = None
    if args.action in ("move", "delete"):
        if not mine:
            raise ToolFailure("BLOCK_NOT_FOUND", f"{unit['unit_name']} 在你的工作區沒有大修方塊")
        if args.block_start:
            day = _day(args.block_start, ctx.today).isoformat()
            target = next((b for b in mine if b["start"] <= day < b["end"]), None)
        elif len(mine) == 1:
            target = mine[0]
        if target is None:
            spans = "、".join(f"{b['start']}～{b['end']}" for b in mine)
            raise ToolFailure("AMBIGUOUS", f"{unit['unit_name']} 有多個方塊：{spans}，請指定 block_start")
    after: Optional[dict] = None
    if args.action in ("add", "move"):
        if not args.start or not args.end:
            raise ToolFailure("INVALID_ARGS", "請提供起日與迄日（迄日不含）")
        start, end = _day(args.start, ctx.today), _day(args.end, ctx.today)
        after = core.normalize_block(
            {
                "block_id": target["block_id"] if target else f"a{uuid.uuid4().hex[:12]}",
                "unit_id": unit["unit_id"],
                "start": start.isoformat(),
                "end": end.isoformat(),
                "outage_mw": args.outage_mw if args.outage_mw is not None else (target or {}).get("outage_mw"),
                "note": args.note if args.note is not None else (target or {}).get("note") or "",
            }
        )
    new_blocks = [b for b in blocks if not (target and b["block_id"] == target["block_id"])]
    if after:
        new_blocks.append(after)
    new_blocks = core.sorted_blocks(new_blocks)
    periods = await outage_vcs.unit_periods()
    exempt = frozenset(u["unit_id"] for u in units if u["outage_exempt"])
    pending = frozenset(u["unit_id"] for u in units if u.get("review_pending"))
    touched = {after["block_id"]} if after else set()
    issues = [i for i in core.validate_blocks(new_blocks, args.year, periods, exempt, pending) if i["block_id"] in touched]
    if issues:
        raise ToolFailure("INVALID_BLOCKS", "；".join(sorted({i["message"] for i in issues})))
    label = {"add": "新增", "move": "調整", "delete": "刪除"}[args.action]
    fmt = lambda b: f"{b['start']}～{b['end']}" + (f"（{b['outage_mw']:g} MW）" if b.get("outage_mw") else "")  # noqa: E731
    diff = _diff_rows(
        [
            ("機組", unit["unit_name"] if target else None, unit["unit_name"] if after else None),
            ("期間（迄日不含）", fmt(target) if target else None, fmt(after) if after else "刪除"),
            ("工作區分支", None, ws["branch"]),
        ]
    )
    link = _outage_link(args.year)
    body = {
        "base_commit_id": ws["base_commit_id"],
        "blocks": new_blocks,
        "adjustments": ws.get("adjustments") or [],
        "expected_version": ws["version"],
    }
    return _proposal_output(
        _proposal(
            "outage.block",
            f"{label} {unit['unit_name']} 的大修方塊（{args.year}，只改工作區）",
            "PUT",
            f"/power/outage/repos/{args.year}/workspace",
            body,
            diff,
            link,
            {
                "page": "outage",
                "year": args.year,
                "branch": ws["branch"],
                "action": args.action,
                "unit_id": unit["unit_id"],
                "block_id": target["block_id"] if target else None,
                "block": after,
            },
        )
    )


# ---------- 系統管理 ----------


async def _list_users(_args: NoArgs, _ctx: ToolContext) -> ToolOutput:
    rows = [
        {
            "account": u["account"],
            "user_name": u["user_name"],
            "role_name": u["role_name"],
            "active": "啟用" if u["is_active"] else "停用",
            "must_change_password": "是" if u["must_change_password"] else "否",
        }
        for u in await admin_users.alist_users()
    ]
    return ToolOutput(
        {"user_count": len(rows), "active_count": sum(1 for r in rows if r["active"] == "啟用")},
        rows=rows,
        columns=[("account", "帳號"), ("user_name", "姓名"), ("role_name", "角色"), ("active", "狀態")],
        link={"path": "/admin/users", "label": "帳號權限"},
        card_title="帳號",
    )


async def _list_roles(_args: NoArgs, _ctx: ToolContext) -> ToolOutput:
    rows = [
        {
            "role_code": r["role_code"],
            "role_name": r["role_name"],
            "user_count": int(r["user_count"]),
            "permission_count": int(r["permission_count"]),
        }
        for r in await admin_rbac.alist_roles()
    ]
    return ToolOutput(
        {"role_count": len(rows)},
        rows=rows,
        columns=[("role_code", "代碼"), ("role_name", "角色"), ("user_count", "帳號數"), ("permission_count", "權限數")],
        link={"path": "/admin/users", "label": "帳號權限"},
        card_title="角色",
    )


class RoleArgs(Args):
    role: str = Field(description="角色代碼或名稱，例如 admin、power、資料課")


async def _role_permissions(args: RoleArgs, _ctx: ToolContext) -> ToolOutput:
    role = await q.arole_permissions(args.role)
    if role is None:
        raise ToolFailure("ROLE_NOT_FOUND", f"找不到角色「{args.role}」")
    rows = [{"permission": p, "display_name": d} for p, d in zip(role["permissions"], role["display_names"])]
    return ToolOutput(
        {"role_code": role["role_code"], "role_name": role["role_name"], "permission_count": len(rows)},
        rows=rows,
        columns=[("permission", "權限"), ("display_name", "名稱")],
        link={"path": "/admin/users", "label": "帳號權限"},
        card_title=f"{role['role_name']} 的權限",
    )


class AuditArgs(Args):
    action: Optional[str] = Field(None, description="動作代碼，例如 login_success、login_failed、outage_commit、assistant_ask")
    actor: Optional[str] = Field(None, description="操作者帳號")
    days: Optional[int] = Field(None, ge=1, le=90, description="最近幾天（含今天），例如「最近 7 天」填 7；填了就不用填日期")
    date_from: Optional[str] = Field(None, description="起日 YYYY-MM-DD，預設 7 天前")
    date_to: Optional[str] = Field(None, description="迄日（含）YYYY-MM-DD，預設今天")
    limit: int = Field(20, ge=1, le=50, description="最多列幾筆")


async def _audit_search(args: AuditArgs, ctx: ToolContext) -> ToolOutput:
    if args.days:
        until_day = ctx.today
        since_day = ctx.today - timedelta(days=args.days - 1)
    else:
        until_day = _day(args.date_to, ctx.today)
        since_day = _day(args.date_from, until_day - timedelta(days=6))
    if (until_day - since_day).days > 90:
        since_day = until_day - timedelta(days=90)
    since = datetime.combine(since_day, datetime.min.time())
    until = datetime.combine(until_day + timedelta(days=1), datetime.min.time())
    rows, total, by_actor = await q.aaudit_search(since, until, args.action, args.actor, args.limit)
    return ToolOutput(
        {
            "range": f"{since_day}～{until_day}",
            "total": total,
            "count_by_actor": by_actor,
            "listed": len(rows),
            "note": "count_by_actor 是區間內每個操作者的總筆數；rows 只列最新幾筆。稽核紀錄只保存 90 天",
        },
        rows=rows,
        columns=[("created_at", "時間"), ("actor", "操作者"), ("action", "動作"), ("target", "對象")],
        card_title="稽核紀錄",
    )


async def _list_api_keys(_args: NoArgs, ctx: ToolContext) -> ToolOutput:
    now = datetime.now().astimezone()
    rows = []
    for k in await api_keys.alist_keys():
        if k.get("revoked_at"):
            state = "已撤銷"
        elif k.get("effective_to") and k["effective_to"] <= now:
            state = "已過期"
        elif k.get("effective_from") and k["effective_from"] > now:
            state = "尚未生效"
        else:
            state = "有效"
        rows.append(
            {
                "name": k["name"],
                "key_prefix": k["key_prefix"],
                "state": state,
                "effective_to": k.get("effective_to"),
                "last_used_at": k.get("last_used_at"),
            }
        )
    return ToolOutput(
        {"key_count": len(rows), "active_count": sum(1 for r in rows if r["state"] == "有效")},
        rows=rows,
        columns=[("name", "名稱"), ("key_prefix", "前綴"), ("state", "狀態"), ("effective_to", "到期"), ("last_used_at", "最後使用")],
        link={"path": "/admin/api-keys", "label": "API KEY 管理"},
        card_title="API KEY",
    )


TOOLS: tuple[Tool, ...] = (
    Tool("get_today_overview", "今天總覽", "取得今天的系統總覽：大修排程年度與最近版本、機組商轉數與容量、帳號與 API KEY 數。只在籠統問「今天」「現況」「總覽」時用；問具體項目（機組、大修方塊、帳號、API KEY）改用對應工具。只回傳使用者有權限的區塊。", None, NoArgs, _today_overview),
    Tool("my_profile", "我的帳號", "查目前登入者的帳號、姓名、角色與權限。", None, NoArgs, _my_profile),
    Tool("list_my_pages", "可進入的頁面", "列出目前登入者可以進入的功能頁面與網址。問「有哪些功能」「去哪裡做」時用。", None, NoArgs, _my_pages),
    Tool("search_help", "操作說明", "查本系統的操作步驟說明，涵蓋登入改密、資料課導覽、大修排程、版本管控、電廠機組、GDIS、帳號權限、API KEY 與助理能做什麼。問「怎麼做」「如何」「在哪裡」「忘記」或問助理功能時一律先用，不論問題是否提到新增或修改。", None, HelpArgs, _search_help),
    Tool("describe_schema", "可查檢視", "列出你有權限查詢的助理檢視與欄位。寫 SQL 前先呼叫。常見清單問題仍用具名查詢工具。", None, SchemaArgs, _describe_schema),
    Tool("run_readonly_sql", "唯讀 SQL", "對已授權的助理檢視執行一句 SELECT。只在具名查詢工具答不到的複雜 JOIN、彙總或篩選時使用。不可查實體表，也不可寫入。", None, SqlArgs, _run_readonly_sql),
    Tool("list_fuels", "燃料清單", "列出燃料管理表：燃料名稱、類別、是否需排大修、使用中的機組數。", "power.unit.manage", NoArgs, _list_fuels),
    Tool("list_plants", "電廠清單", "列出電廠：名稱、權屬、機組數與指定日期狀態。", "power.unit.manage", PlantArgs, _list_plants),
    Tool("list_units", "虛擬機組清單", "列出虛擬機組並可依電廠、燃料、名稱、狀態篩選；回傳指定日期的狀態與實體機組加總容量。問機組數量、合計容量、某機組狀態時用。", "power.unit.manage", UnitArgs, _list_units),
    Tool("list_outage_years", "大修排程年度", "列出已建立大修排程的年度與各年度版本數。", "power.outage.view", NoArgs, _outage_years),
    Tool("outage_log", "大修版本紀錄", "列出某年度大修排程最近的 commit：時間、作者、說明、指向的分支與標籤。問「誰最近改了」「最近的版本」時用。", "power.outage.view", LogArgs, _outage_log),
    Tool("outage_commit_detail", "版本變更內容", "查某年度某一個版本相對上一版改了哪些大修方塊。", "power.outage.view", CommitArgs, _outage_commit),
    Tool("outage_diff", "版本差異", "比較某年度兩個版本（分支、標籤或 commit）之間大修方塊的差異。", "power.outage.view", DiffArgs, _outage_diff),
    Tool("outage_refs", "分支與標籤", "列出某年度大修排程的所有分支與標籤及其指向的版本。", "power.outage.view", YearArgs, _outage_refs),
    Tool("outage_blocks", "大修方塊", "查某年度某版本（預設 main）的大修方塊，可依機組／電廠與日期區間篩選；回傳方塊數、機組數與合計檢修容量。問「幾月有哪些機組大修」「某機組何時大修」時用。", "power.outage.view", BlockArgs, _outage_blocks),
    Tool("outage_units_for_year", "年度實體機組", "列出某年度有上線的實體機組，以及哪些需要排大修。", "power.outage.view", YearArgs, _outage_units),
    Tool("outage_reserve", "備轉容量率", "查某年度某需求情境下，指定版本（預設 main）每天的日／夜尖峰備轉容量率、最低日與低於門檻的日子。問備轉、供電是否足夠、哪幾天不夠時用。", "power.outage.view", ReserveArgs, _outage_reserve),
    Tool("my_outage_workspace", "我的工作區", "查目前登入者在某年度大修排程工作區的狀態與未提交的變更。", "power.outage.view", YearArgs, _my_workspace),
    Tool("propose_plant", "電廠變更預覽", "使用者要新增或修改電廠時用。新增時不要追問細目，立刻呼叫；只帶使用者已說的欄位，缺的留空。工具會準備預設表單，使用者按前往填寫後再到表單儲存。修改既有電廠才產生確認預覽。", "power.unit.manage", PlantProposeArgs, _propose_plant, form_draft=True, form_subjects=("電廠",)),
    Tool("propose_unit", "虛擬機組變更預覽", "使用者要新增或修改虛擬機組時用。新增時不要追問電廠、代碼、名稱或燃料，立刻呼叫；只帶使用者已說的欄位，缺的留空。容量由實體機組加總，不要追問。工具會準備預設表單，使用者按前往填寫後再到表單儲存。修改既有虛擬機組才產生確認預覽。", "power.unit.manage", UnitProposeArgs, _propose_unit, form_draft=True, form_subjects=("機組", "虛擬機組")),
    Tool("propose_fuel", "燃料變更預覽", "使用者要新增或修改燃料時用：產生變更預覽，使用者按確認後才會生效。", "power.unit.manage", FuelProposeArgs, _propose_fuel),
    Tool("propose_outage_block", "大修方塊變更預覽", "使用者要在大修排程新增、移動或刪除某機組的大修方塊時用：產生只改本人工作區的預覽（不會 commit），使用者按確認後才會生效。新增與移動需要使用者給明確的起日與迄日；只說月份或期間不明時先問，不要呼叫。整台停機不要填 outage_mw。", "power.outage.edit", OutageProposeArgs, _propose_outage),
    Tool("list_users", "帳號清單", "列出系統帳號、姓名、角色與啟用狀態。", "admin.users", NoArgs, _list_users),
    Tool("list_roles", "角色清單", "列出角色與各角色的帳號數、權限數（不含權限明細）。問某個角色有哪些權限時改用 role_permissions。", "admin.users", NoArgs, _list_roles),
    Tool("role_permissions", "角色權限", "查某個角色擁有哪些權限。", "admin.users", RoleArgs, _role_permissions),
    Tool("audit_search", "稽核紀錄", "查稽核紀錄（登入、改密、帳號異動、大修 commit 等），最多 90 天內。", "admin.users", AuditArgs, _audit_search),
    Tool("list_api_keys", "API KEY 清單", "列出 API KEY 的名稱、前綴、狀態與到期日（不含金鑰本身）。", "admin.api_keys", NoArgs, _list_api_keys),
)
_BY_NAME = {t.name: t for t in TOOLS}


class ToolFailure(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        next: str = "",
        missing: Optional[list[str]] = None,
        options: Optional[list[str]] = None,
        total: Optional[int] = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.next = next
        self.missing = missing
        self.options = options
        self.total = total


_REPO_ERRORS = {
    "REPO_NOT_FOUND": "這個年度尚未建立大修排程",
    "COMMIT_NOT_FOUND": "找不到這個版本",
    "SCENARIO_NOT_FOUND": "找不到這個需求情境",
}


def _strip_form_placeholders(tool: Tool, args: Args) -> Args:
    descriptions = contract.field_descriptions(tool.args)
    updates = {}
    for name, value in args.model_dump().items():
        if name == "action":
            continue
        if contract.is_placeholder(value, descriptions.get(name, "")):
            updates[name] = None
    return args.model_copy(update=updates) if updates else args


def _confirm_guard(tool: Tool, args: Args, ctx: ToolContext) -> None:
    """確認預覽只接受使用者給過的必填欄位；缺欄、範例字、對話沒出現的猜測值一律失敗。"""
    descriptions = contract.field_descriptions(tool.args)
    dumped = args.model_dump()
    placeholders = [
        name
        for name, value in dumped.items()
        if name != "action" and contract.is_placeholder(value, descriptions.get(name, ""))
    ]
    if placeholders:
        raise ToolFailure(
            "PLACEHOLDER",
            "參數含有範例字或欄位說明，請改用使用者說過的內容；沒說的不要填。",
            missing=placeholders,
        )

    missing: list[str] = []
    grounded_fields: list[tuple[str, Any]] = []
    if tool.name == "propose_fuel":
        if dumped.get("action") == "create":
            for key, label in (("fuel_code", "燃料代碼"), ("fuel_name", "燃料名稱"), ("category", "類別")):
                if not dumped.get(key):
                    missing.append(label)
                else:
                    grounded_fields.append((label, dumped[key]))
        else:
            if not dumped.get("fuel"):
                missing.append("燃料")
            else:
                grounded_fields.append(("燃料", dumped["fuel"]))
    elif tool.name == "propose_plant":
        if not dumped.get("plant"):
            missing.append("電廠")
        else:
            grounded_fields.append(("電廠", dumped["plant"]))
        if dumped.get("plant_name"):
            grounded_fields.append(("電廠名稱", dumped["plant_name"]))
        if dumped.get("plant_code"):
            grounded_fields.append(("電廠代碼", dumped["plant_code"]))
    elif tool.name == "propose_unit":
        if not dumped.get("unit"):
            missing.append("機組")
        else:
            grounded_fields.append(("機組", dumped["unit"]))
        if dumped.get("unit_name"):
            grounded_fields.append(("機組名稱", dumped["unit_name"]))
        if dumped.get("unit_code"):
            grounded_fields.append(("機組代碼", dumped["unit_code"]))
    elif tool.name == "propose_outage_block":
        if not dumped.get("unit"):
            missing.append("機組")
        else:
            grounded_fields.append(("機組", dumped["unit"]))
        if dumped.get("action") in ("add", "move"):
            if not dumped.get("start"):
                missing.append("起日")
            if not dumped.get("end"):
                missing.append("迄日")
        if dumped.get("block_start"):
            grounded_fields.append(("原起日", dumped["block_start"]))
    if missing:
        raise ToolFailure("MISSING_FIELDS", "還缺：" + "、".join(missing) + "。請向使用者確認，不可自己猜。", missing=missing)

    if not ctx.user_texts:
        return
    ungrounded = [label for label, value in grounded_fields if not contract.mentioned(ctx.user_texts, value)]
    if tool.name == "propose_outage_block" and dumped.get("action") in ("add", "move") and dumped.get("start") and dumped.get("end"):
        dates, month_days, has_day = contract.date_evidence(ctx.user_texts)
        try:
            start = date.fromisoformat(str(dumped["start"])[:10])
            end = date.fromisoformat(str(dumped["end"])[:10])
        except ValueError as extra:
            raise ToolFailure("INVALID_ARGS", "日期請用 YYYY-MM-DD", missing=["起日", "迄日"]) from extra
        if not has_day:
            ungrounded.extend(["起日", "迄日"])
        else:
            if not contract.date_grounded(start, dates, month_days):
                ungrounded.append("起日")
            if not contract.date_grounded(end, dates, month_days, allow_prev=True):
                ungrounded.append("迄日")
    if ungrounded:
        labels = list(dict.fromkeys(ungrounded))
        raise ToolFailure(
            "UNGROUNDED",
            "這些內容使用者還沒說清楚：" + "、".join(labels) + "。請追問，不可用預設值或範例日期。",
            missing=labels,
        )


def _is_confirm_preview(tool: Tool, args: Args) -> bool:
    if tool.name in {"propose_fuel", "propose_outage_block"}:
        return True
    if tool.name in {"propose_plant", "propose_unit"}:
        return getattr(args, "action", None) == "update"
    return False


def allowed_tools(permissions: set[str]) -> list[Tool]:
    return [t for t in TOOLS if t.permission is None or t.permission in permissions]


def get_tool(name: str) -> Optional[Tool]:
    return _BY_NAME.get(name)


@dataclass
class ToolRun:
    name: str
    title: str
    args: dict
    ok: bool
    ms: int
    payload: dict
    row_count: Optional[int] = None
    card: Optional[dict] = None
    link: Optional[dict] = None
    proposal: Optional[dict] = None

    def for_model(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, default=str)

    def trace(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "args": self.args,
            "ok": self.ok,
            "ms": self.ms,
            "row_count": self.row_count,
            "error": None if self.ok else self.payload.get("message"),
            "next": None if self.ok else self.payload.get("next"),
            "link": self.link,
            "card": self.card,
        }


async def run_tool(name: str, raw_args: dict, ctx: ToolContext) -> ToolRun:
    started = time.perf_counter()
    tool = get_tool(name)

    def fail(
        code: str,
        message: str,
        title: str = name,
        *,
        next_step: str = "",
        missing: Optional[list[str]] = None,
        options: Optional[list[str]] = None,
        total: Optional[int] = None,
    ) -> ToolRun:
        payload = contract.fail_payload(code, message, next_step=next_step, missing=missing, options=options, total=total)
        return ToolRun(name, title, raw_args, False, int((time.perf_counter() - started) * 1000), payload)

    if tool is None:
        return fail("UNKNOWN_TOOL", f"沒有名為 {name} 的工具")
    if tool.permission and tool.permission not in ctx.permissions:
        return fail("PERMISSION_DENIED", f"你沒有 {tool.permission} 權限，無法使用「{tool.title}」", tool.title)
    try:
        args = tool.args.model_validate(raw_args or {})
    except ValidationError as exc:
        missing = [".".join(str(p) for p in e["loc"]) for e in exc.errors() if e.get("loc")]
        detail = "；".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())
        return fail("INVALID_ARGS", f"參數錯誤：{detail}", tool.title, missing=missing)
    if tool.form_draft and getattr(args, "action", None) == "create":
        args = _strip_form_placeholders(tool, args)
    try:
        if _is_confirm_preview(tool, args):
            _confirm_guard(tool, args, ctx)
        out = await tool.handler(args, ctx)
    except ToolFailure as exc:
        return fail(
            exc.code,
            exc.message,
            tool.title,
            next_step=exc.next,
            missing=exc.missing,
            options=exc.options,
            total=exc.total,
        )
    except ValueError as extra:
        code = str(extra)
        if code == "REPO_NOT_FOUND":
            years = [str(y["plan_year"]) for y in await home.aoutage_years(limit=10)]
            known = f"；已建立的年度：{'、'.join(years)}" if years else "；目前沒有任何年度"
            return fail(
                code,
                f"{getattr(args, 'year', '')} 年度尚未建立大修排程{known}。若使用者要建立年度，請先查操作說明。",
                tool.title,
                next_step="search_help",
                options=years,
                total=len(years),
            )
        if code in _REPO_ERRORS:
            return fail(code, _REPO_ERRORS[code], tool.title)
        if code == "INVALID_DATE" or "isoformat" in code:
            return fail("INVALID_ARGS", "日期格式請用 YYYY-MM-DD", tool.title)
        if code.startswith("SQL_"):
            return fail(code, "SQL 查詢不被允許或執行失敗。", tool.title, next_step="lookup")
        raise

    limit = get_settings().ASSISTANT_MAX_ROWS
    rows = _scrub(out.rows) if out.rows is not None else None
    payload: dict = {"ok": True, **_scrub(out.data)}
    card = None
    row_count = None
    if rows is not None:
        row_count = len(rows)
        payload["row_count"] = row_count
        payload["truncated"] = row_count > limit
        payload["rows"] = rows[:limit]
        if out.columns:
            card = {
                "kind": "table",
                "title": out.card_title or tool.title,
                "columns": [{"key": k, "label": label} for k, label in out.columns],
                "rows": rows[:limit],
                "row_count": row_count,
            }
    if out.link:
        payload["link"] = out.link
    return ToolRun(
        tool.name,
        tool.title,
        args.model_dump(exclude_none=True),
        True,
        int((time.perf_counter() - started) * 1000),
        payload,
        row_count,
        card,
        out.link,
        out.proposal,
    )
