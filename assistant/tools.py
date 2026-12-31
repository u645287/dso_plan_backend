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
from schemas.power_schemas import UNIT_CODE_PATTERN, FuelBody, ManagementBody, UnitBody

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
    total: Optional[int] = None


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


_MODEL_DROP_KEYS = {"link"}


def _compact_for_model(value: Any) -> Any:
    """送給模型的工具結果去掉畫面連結與空值，縮短第二輪上下文。"""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in _MODEL_DROP_KEYS:
                continue
            compacted = _compact_for_model(item)
            if compacted in (None, "", [], {}):
                continue
            out[key] = compacted
        return out
    if isinstance(value, list):
        return [_compact_for_model(item) for item in value]
    return value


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
    found = await help_docs.asearch_bundle(args.query, ctx.permissions)
    hits = found["hits"]
    data: dict = {"hits": [{"title": h["title"], "path": h["path"], "content": h["content"]} for h in hits]}
    locked = found["restricted"]
    if locked:
        data["restricted"] = locked
        data["restricted_note"] = "這些說明需要使用者沒有的權限；若問題問的是它們，請說明使用者沒有該權限，不可自行描述步驟或頁面。"
    if not hits:
        data["note"] = "說明裡沒有符合的項目，不可自行補充步驟或頁面名稱。"
    return ToolOutput(
        data,
        link={"path": hits[0]["path"], "label": hits[0]["title"]} if hits and hits[0]["path"] else None,
    )


# ---------- 管理單位與機組 ----------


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
        link={"path": "/power/units", "label": "管理單位與機組"},
        card_title="燃料",
    )


_KIND_LABEL = {"plant": "電廠", "office": "總管理處", "purchase": "購電整合"}


def _kind_label(plant: dict) -> str:
    return _KIND_LABEL.get(plant.get("management_kind") or "plant", "電廠")


def _ownership_label(plant: dict) -> str:
    if plant.get("management_kind") == "office":
        return "國營"
    if plant.get("management_kind") == "purchase":
        return "民營"
    return {"own": "國營", "ipp": "民營"}.get(plant.get("ownership") or "", "")


class ManagementArgs(Args):
    ownership: Optional[Literal["own", "ipp"]] = Field(
        None, description="只看某類所屬：own 國營／自有、ipp 民營／IPP。問全部時留空"
    )
    scope: Optional[Literal["plant", "office", "purchase", "all"]] = Field(
        "plant",
        description="plant 只列電廠（預設，不含總管理處與購電整合）；office 只列總管理處；purchase 只列購電整合；all 三種管理單位都列",
    )


async def _list_management_units(args: ManagementArgs, ctx: ToolContext) -> ToolOutput:
    from repository import power_pages

    scope = args.scope or "plant"
    page = await power_pages.alist_management_page(
        page=1,
        page_size=get_settings().ASSISTANT_MAX_ROWS,
        ownership=args.ownership,
        management_kind=None if scope == "all" else scope,
    )
    rows = []
    for p in page["items"]:
        rows.append(
            {
                "management_code": p["management_code"],
                "management_name": p["management_name"],
                "kind": _kind_label(p),
                "ownership": _ownership_label(p),
                "unit_count": p["unit_count"],
            }
        )
    count_key = {
        "purchase": "purchase_count",
        "office": "office_count",
        "all": "management_count",
    }.get(scope, "plant_count")
    title = {"purchase": "購電整合", "office": "總管理處", "all": "管理單位"}.get(scope, "電廠")
    return ToolOutput(
        {count_key: page["total"], "scope": scope},
        rows=rows,
        columns=[
            ("management_name", "管理單位"),
            ("kind", "種類"),
            ("ownership", "所屬"),
            ("unit_count", "機組數"),
        ],
        link={"path": "/power/units", "label": "管理單位與機組"},
        card_title=title,
        total=page["total"],
    )


class UnitArgs(Args):
    plant: Optional[str] = Field(None, description="管理單位名稱或代碼關鍵字")
    fuel: Optional[str] = Field(None, description="燃料名稱關鍵字，例如 燃煤、燃氣、核能")
    unit: Optional[str] = Field(None, description="機組名稱或代碼關鍵字")
    status: Optional[Literal["commercial", "test", "not_online", "retired"]] = Field(
        None, description="只看某狀態：commercial 商轉、test 測試、not_online 尚未上線、retired 已除役"
    )
    on_date: Optional[str] = Field(None, description="判斷狀態與容量的日期 YYYY-MM-DD，預設今天")


def _physical_periods(pu: dict) -> list[dict]:
    from repository.periods import resolve_physical_periods

    return resolve_physical_periods(pu.get("periods") or [])


def _sum_physical_capacity(unit: dict, day: date) -> Optional[float]:
    total = 0.0
    found = False
    for pu in unit.get("physical_units") or []:
        cap = q.capacity_on(_physical_periods(pu), day)
        if cap is not None:
            total += cap
            found = True
    return round(total, 6) if found else None


def _virtual_status(unit: dict, day: date) -> str:
    kids = unit.get("physical_units") or []
    if not kids:
        return "not_online"
    statuses = [q.unit_status_on(_physical_periods(pu), day) for pu in kids]
    for pref in ("commercial", "test", "not_online", "retired"):
        if pref in statuses:
            return pref
    return "not_online"


def _period_on(periods: list[dict], day: date) -> Optional[dict]:
    return next(
        (
            p
            for p in periods
            if (not p.get("effective_from") or date.fromisoformat(str(p["effective_from"])[:10]) <= day)
            and (not p.get("effective_to") or day < date.fromisoformat(str(p["effective_to"])[:10]))
        ),
        None,
    )


def _virtual_period_on(unit: dict, day: date) -> Optional[dict]:
    for pu in unit.get("physical_units") or []:
        period = _period_on(_physical_periods(pu), day)
        if period:
            return period
    return None


async def _list_units(args: UnitArgs, ctx: ToolContext) -> ToolOutput:
    from repository import power_pages

    day = _day(args.on_date, ctx.today)
    unfiltered = not any((args.plant, args.unit, args.fuel, args.status))
    sample_limit = get_settings().ASSISTANT_MAX_ROWS
    if unfiltered:
        page = await power_pages.alist_units_page(page=1, page_size=sample_limit, day=day)
        ids = [u["unit_id"] for u in page["items"]]
        total_count = int(page["total"])
        loaded = {u["unit_id"]: u for u in page["items"]}
        sample_ids = ids
        scan_ids = ids
    else:
        ids = await power_pages.amatch_unit_ids(
            plant=args.plant or "",
            unit=args.unit or "",
            fuel=args.fuel or "",
            status=args.status,
            day=day,
        )
        total_count = len(ids)
        sample_ids = ids[:sample_limit]
        detail_ids = ids if len(ids) <= 400 else sample_ids
        loaded = {u["unit_id"]: u for u in await power_units.alist_units(unit_ids=detail_ids)}
        scan_ids = ids if len(ids) <= 400 else sample_ids
    rows = []
    by_status: dict[str, int] = {}
    total_mw = 0.0
    for uid in scan_ids:
        u = loaded.get(uid)
        if not u:
            continue
        status = _virtual_status(u, day)
        on_day = _virtual_period_on(u, day)
        row = {
            "management_name": u["management_name"],
            "unit_code": u["unit_code"],
            "unit_name": u["unit_name"],
            "primary_fuel": u.get("primary_fuel_name") or (on_day or {}).get("primary_fuel_name"),
            "secondary_fuel": u.get("secondary_fuel_name") or (on_day or {}).get("secondary_fuel_name"),
            "status": STATUS_LABELS.get(status, status),
            "capacity_mw": u.get("capacity_mw")
            if day == ctx.today
            else _sum_physical_capacity(u, day),
        }
        if uid in sample_ids:
            rows.append(row)
        if not unfiltered and len(ids) <= 400:
            by_status[row["status"]] = by_status.get(row["status"], 0) + 1
            total_mw += row["capacity_mw"] or 0
    if unfiltered or len(ids) > 400:
        by_status = {}
        total_mw = 0.0
        status_rows = await power_pages.aunit_status_counts(None if unfiltered else ids, day)
        for item in status_rows:
            label = STATUS_LABELS.get(item["status"], item["status"])
            by_status[label] = int(item["n"])
            total_mw += float(item["capacity_mw"] or 0)
    return ToolOutput(
        {"on_date": day.isoformat(), "unit_count": total_count, "count_by_status": by_status, "total_capacity_mw": round(total_mw, 6)},
        rows=rows,
        columns=[
            ("management_name", "管理單位"),
            ("unit_name", "機組"),
            ("primary_fuel", "主燃料"),
            ("status", "狀態"),
            ("capacity_mw", "容量 MW"),
        ],
        link={"path": "/power/units", "label": "管理單位與機組"},
        card_title="機組",
        total=total_count,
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
                    "management_name": "調整項",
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
                "management_name": u.get("management_name"),
                "unit_name": u.get("unit_name") or c["unit_id"],
                "before": f"{before['start']}～{before['end']}" if before else "",
                "after": f"{after['start']}～{after['end']}" if after else "",
                "fields": "、".join(c.get("fields") or []),
            }
        )
    return rows


_CHANGE_COLUMNS = [("kind", "異動"), ("management_name", "管理單位"), ("unit_name", "機組"), ("before", "原期間"), ("after", "新期間")]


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
    unit: Optional[str] = Field(None, description="機組或管理單位名稱關鍵字")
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
        if not _match(args.unit, u.get("unit_name"), u.get("unit_code"), u.get("management_name")):
            continue
        mw = b["outage_mw"] if b["outage_mw"] is not None else q.capacity_on(u.get("periods") or [], start)
        total_mw += mw or 0
        rows.append(
            {
                "management_name": u.get("management_name"),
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
            "unit_count": len({(r["management_name"], r["unit_name"]) for r in rows}),
            "sum_outage_mw": round(total_mw, 6),
            "note": "end_exclusive 為迄日不含；partial=true 代表只檢修部分容量",
        },
        rows=rows,
        columns=[("management_name", "管理單位"), ("unit_name", "機組"), ("start", "起日"), ("end_exclusive", "迄日(不含)"), ("days", "天數"), ("outage_mw", "檢修 MW")],
        link=_outage_link(args.year),
        card_title=f"{args.year} {args.ref} 大修方塊",
    )


async def _outage_units(args: YearArgs, _ctx: ToolContext) -> ToolOutput:
    units = [
        u
        for u in await outage_vcs.aunits_for_year(args.year)
        if u.get("management_kind") == "plant" and u.get("management_ownership") == "own"
    ]
    in_year = [u for u in units if u.get("in_year")]
    schedulable = [u for u in in_year if u.get("schedulable")]
    limit = get_settings().ASSISTANT_MAX_ROWS
    rows = [
        {
            "management_name": u["management_name"],
            "unit_name": u["unit_name"],
            "fuel": u["primary_fuel_name"],
            "schedulable": "需排大修",
        }
        for u in schedulable[:limit]
    ]
    return ToolOutput(
        {
            "year": args.year,
            "unit_count": len(in_year),
            "schedulable_count": len(schedulable),
            "exempt_count": sum(1 for u in in_year if u.get("outage_exempt")),
            "pending_count": sum(1 for u in in_year if u.get("review_pending")),
        },
        rows=rows,
        columns=[("management_name", "管理單位"), ("unit_name", "機組"), ("fuel", "燃料"), ("schedulable", "大修")],
        link=_outage_link(args.year),
        card_title=f"{args.year} 年度機組",
        total=len(schedulable),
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
_UNITS_LINK = {"path": "/power/units", "label": "管理單位與機組"}
_OWNERSHIP = {"own": "國營", "ipp": "民營"}
_CLEAR = {"無", "none", "null", "清除", "移除", "-"}


_LOOKUP_HINT = {
    "機組": "請用機組清單或年度機組工具重查",
    "電廠": "請用管理單位清單工具重查",
    "管理單位": "請用管理單位清單工具重查",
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
    for p in sorted(periods, key=lambda x: x.get("effective_from") or ""):
        span = f"{p.get('effective_from') or '最早'}～{p.get('effective_to') or '持續'}"
        if with_unit:
            span += f" {STATUS_LABELS.get(p.get('status'), p.get('status') or '')}".rstrip()
            if p.get("capacity_mw") is not None:
                span += f" {float(p['capacity_mw']):.6f}".rstrip("0").rstrip(".") + " MW"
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


def _code_ok(value: Optional[str], what: str, allow_hash: bool = False) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    pattern = UNIT_CODE_PATTERN if allow_hash else r"[A-Za-z0-9_-]{1,32}"
    if not re.fullmatch(pattern, text):
        allowed = "英數、底線、連字號、# 或 &" if allow_hash else "英數、底線或連字號"
        raise ToolFailure("INVALID_ARGS", f"{what}只能用{allowed}，最長 32 字")
    return text


class ManagementProposeArgs(Args):
    action: Literal["create", "update"] = Field(description="create 新增管理單位；update 修改既有管理單位")
    plant: Optional[str] = Field(None, description="update 時要修改的管理單位名稱或代碼")
    management_code: Optional[str] = Field(None, description="管理單位代碼（英數、底線、連字號）；新增時有講才填，沒講就留空")
    management_name: Optional[str] = Field(None, description="管理單位名稱；新增時有講才填，沒講就留空")
    management_kind: Optional[Literal["plant", "office"]] = Field(
        None, description="plant 電廠、office 總管理處。新增預設 plant。購電整合不可新增或改種類"
    )
    ownership: Optional[Literal["own", "ipp"]] = Field(None, description="own 國營／自有、ipp 民營／IPP。總管理處固定 own")
    sort_order: Optional[int] = Field(None, description="排序")


async def _propose_management(args: ManagementProposeArgs, ctx: ToolContext) -> ToolOutput:
    del ctx
    current = None
    if args.action == "update":
        current = _pick(
            await power_units.alookup_management(args.plant or ""),
            args.plant,
            ("management_code", "management_name"),
            "管理單位",
        )
    if current is None:
        code = _code_ok(args.management_code, "管理單位代碼")
        name = str(args.management_name or "").strip() or None
        kind = args.management_kind or "plant"
        ownership = "own" if kind == "office" else (args.ownership or "own")
        body = {
            "management_code": code or "",
            "management_name": name or "",
            "management_kind": kind,
            "ownership": ownership,
            "sort_order": args.sort_order if args.sort_order is not None else 0,
        }
        if code:
            taken = await power_units.amanagement_code_owner(code)
            if taken:
                raise ToolFailure("PLANT_EXISTS", f"管理單位代碼 {code} 已被「{taken['management_name']}」使用")
        diff = _diff_rows(
            [
                ("代碼", None, body["management_code"] or None),
                ("名稱", None, body["management_name"] or None),
                ("種類", None, _KIND_LABEL[body["management_kind"]]),
                ("所屬", None, _OWNERSHIP[body["ownership"]]),
                ("排序", None, body["sort_order"]),
            ]
        )
        title = f"新增管理單位「{name}」" if name else "新增管理單位"
        return _proposal_output(
            _proposal(
                "plant.create",
                title,
                "POST",
                "/power/management",
                body,
                diff,
                _UNITS_LINK,
                {"page": "units", "tab": "plants", "dialog": "plant", "id": None, "values": body},
                form_only=True,
            )
        )
    if current.get("management_kind") == "purchase":
        if args.management_code or args.management_kind or args.ownership:
            raise ToolFailure("PLANT_PURCHASE_LOCKED", "購電整合的代碼、種類與所屬不可修改")
    kind = args.management_kind or current.get("management_kind") or "plant"
    if kind == "purchase":
        kind = current.get("management_kind")
    ownership = "own" if kind == "office" else (args.ownership or current.get("ownership") or "own")
    body = {
        "management_code": current["management_code"] if current.get("management_kind") == "purchase" else (args.management_code or current["management_code"]),
        "management_name": args.management_name or current["management_name"],
        "management_kind": kind,
        "ownership": "ipp" if kind == "purchase" else ownership,
        "sort_order": args.sort_order if args.sort_order is not None else current["sort_order"],
    }
    body = _validate(ManagementBody, body)
    for key in ("county", "grid_county", "grid_county_reason", "grid_connection"):
        body.pop(key, None)
    taken = await power_units.amanagement_code_owner(body["management_code"])
    if taken and int(taken["management_id"]) != int(current["management_id"]):
        raise ToolFailure("PLANT_EXISTS", f"管理單位代碼 {body['management_code']} 已被「{taken['management_name']}」使用")
    diff = _diff_rows(
        [
            ("代碼", current.get("management_code"), body["management_code"]),
            ("名稱", current.get("management_name"), body["management_name"]),
            ("種類", _KIND_LABEL.get(current.get("management_kind") or "plant"), _KIND_LABEL.get(body["management_kind"])),
            ("所屬", _ownership_label(current), _ownership_label(body)),
            ("排序", current.get("sort_order"), body["sort_order"]),
        ]
    )
    pid = current["management_id"]
    return _proposal_output(
        _proposal(
            "plant.update",
            f"修改管理單位「{body['management_name']}」",
            "PATCH",
            f"/power/management/{pid}",
            body,
            diff,
            _UNITS_LINK,
            {"page": "units", "tab": "plants", "dialog": "plant", "id": pid, "values": body},
        )
    )


class UnitProposeArgs(Args):
    action: Literal["create", "update"] = Field(description="create 新增機組；update 修改既有機組")
    unit: Optional[str] = Field(None, description="update 時要修改的機組名稱或代碼")
    plant: Optional[str] = Field(None, description="所屬管理單位名稱或代碼；新增時有講才填，沒講就留空")
    unit_code: Optional[str] = Field(None, description="機組代碼（英數、底線、連字號、#、&）；新增時有講才填，沒講就留空")
    unit_name: Optional[str] = Field(None, description="機組名稱；新增時有講才填，沒講就留空")
    sort_order: Optional[int] = Field(None, description="排序")
    primary_fuel: Optional[str] = Field(None, description="虛擬機組主燃料名稱或代碼")
    secondary_fuel: Optional[str] = Field(None, description="虛擬機組次燃料名稱或代碼，可空")
    capacity_mw: Optional[float] = Field(None, description="虛擬機組容量由實體機組加總")
    status: Optional[Literal["test", "commercial"]] = Field(None, description="虛擬機組不設狀態")
    effective_from: Optional[str] = Field(None, description="虛擬機組不設生效期間")


def _physical_period_fields(args: UnitProposeArgs) -> bool:
    return bool(args.capacity_mw is not None or args.status or args.effective_from)


async def _propose_unit(args: UnitProposeArgs, ctx: ToolContext) -> ToolOutput:
    current = None
    if args.action == "update":
        picked = _pick(await power_units.alookup_units(args.unit or ""), args.unit, ("unit_code", "unit_name"), "機組")
        current = (await power_units.alist_units(str(picked["unit_id"])))[0]
    plant = _pick(await power_units.alookup_management(args.plant), args.plant, ("management_code", "management_name"), "管理單位") if args.plant else None
    if args.action == "update" and _physical_period_fields(args):
        raise ToolFailure(
            "INVALID_ARGS",
            "虛擬機組不設生效期間、狀態與容量。請到管理單位與機組修改底下的實體機組。",
        )
    fuels = await power_units.alist_fuels()
    primary = _pick(fuels, args.primary_fuel, ("fuel_code", "fuel_name"), "燃料") if args.primary_fuel else None
    secondary = _pick(fuels, args.secondary_fuel, ("fuel_code", "fuel_name"), "燃料") if args.secondary_fuel else None
    if current is None:
        code = _code_ok(args.unit_code, "機組代碼", allow_hash=True)
        name = str(args.unit_name or "").strip() or None
        if code:
            taken = await power_units.aunit_code_owner(code)
            if taken:
                raise ToolFailure("UNIT_EXISTS", f"機組代碼 {code} 已被「{taken['unit_name']}」使用")
        body = {
            "management_id": plant["management_id"] if plant else None,
            "unit_code": code or "",
            "unit_name": name or "",
            "review_pending": False,
            "review_note": None,
            "sort_order": args.sort_order if args.sort_order is not None else 0,
            "elec_ids": [],
            "tech_type_id": None,
            "wind_site": None,
            "primary_fuel_id": primary["fuel_id"] if primary else None,
            "secondary_fuel_id": secondary["fuel_id"] if secondary else None,
        }
        diff = _diff_rows(
            [
                ("管理單位", None, plant["management_name"] if plant else None),
                ("代碼", None, body["unit_code"] or None),
                ("名稱", None, body["unit_name"] or None),
                ("排序", None, body["sort_order"]),
                ("主燃料", None, primary["fuel_name"] if primary else None),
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
    body = {
        "management_id": plant["management_id"] if plant else base.get("management_id"),
        "unit_code": args.unit_code or base.get("unit_code"),
        "unit_name": args.unit_name or base.get("unit_name"),
        "review_pending": bool(base.get("review_pending")),
        "review_note": base.get("review_note"),
        "sort_order": args.sort_order if args.sort_order is not None else base.get("sort_order", 0),
        "elec_ids": list(base.get("elec_ids") or []),
        "tech_type_id": base.get("tech_type_id"),
        "wind_site": base.get("wind_site"),
        "primary_fuel_id": primary["fuel_id"] if primary else base.get("primary_fuel_id"),
        "secondary_fuel_id": secondary["fuel_id"] if secondary else base.get("secondary_fuel_id"),
    }
    if not body["unit_code"] or not body["unit_name"]:
        raise ToolFailure("INVALID_ARGS", "機組需要代碼與名稱，請向使用者確認")
    body = _validate(UnitBody, body)
    for key in ("county", "grid_county", "grid_county_reason", "grid_connection"):
        body.pop(key, None)
    taken = await power_units.aunit_code_owner(body["unit_code"])
    if taken and int(taken["unit_id"]) != int(current["unit_id"]):
        raise ToolFailure("UNIT_EXISTS", f"機組代碼 {body['unit_code']} 已被「{taken['unit_name']}」使用")
    management_name = {
        p["management_id"]: p["management_name"]
        for p in await power_units.alist_management(include_counts=False)
    }
    fuel_names = {f["fuel_id"]: f["fuel_name"] for f in fuels}
    diff = _diff_rows(
        [
            ("管理單位", management_name.get(base.get("management_id")), management_name[body["management_id"]]),
            ("代碼", base.get("unit_code"), body["unit_code"]),
            ("名稱", base.get("unit_name"), body["unit_name"]),
            ("排序", base.get("sort_order"), body["sort_order"]),
            ("主燃料", fuel_names.get(base.get("primary_fuel_id")), fuel_names.get(body.get("primary_fuel_id"))),
            ("次燃料", fuel_names.get(base.get("secondary_fuel_id")), fuel_names.get(body.get("secondary_fuel_id"))),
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
    fuel_code: Optional[str] = Field(None, description="燃料代碼（英文小寫開頭，可用數字、底線與括號），新增時必填，修改時可改")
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
    body = {**base, **given}
    if not body["fuel_code"] or not body["fuel_name"] or not body["category"]:
        raise ToolFailure("INVALID_ARGS", "新增燃料需要代碼、名稱與類別，請向使用者確認")
    body = _validate(FuelBody, body)
    body["light_color"], body["dark_color"] = body["light_color"].upper(), body["dark_color"].upper()
    current_id = current["fuel_id"] if current else None
    if any(f["fuel_code"] == body["fuel_code"] and f["fuel_id"] != current_id for f in fuels):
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
    units = await outage_vcs.amatch_units_for_year(args.year, args.unit or "")
    unit = _pick(units, args.unit, ("unit_code", "unit_name", "virtual_unit_code", "virtual_unit_name"), "機組")
    if not unit["schedulable"]:
        reason = (
            "該年沒有上線"
            if not unit["in_year"]
            else "尚待確認"
            if unit.get("review_pending")
            else "不是自有電廠機組"
            if unit.get("management_kind") != "plant" or unit.get("management_ownership") != "own"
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
    block_ids = [b["unit_id"] for b in new_blocks]
    periods = await outage_vcs.unit_periods(unit_ids=block_ids)
    exempt = outage_vcs.exempt_from_periods(periods)
    pending = frozenset(u["unit_id"] for u in units if u.get("review_pending"))
    out_of_scope = frozenset(
        u["unit_id"]
        for u in units
        if u.get("management_kind") != "plant" or u.get("management_ownership") != "own"
    )
    touched = {after["block_id"]} if after else set()
    issues = [
        i
        for i in core.validate_blocks(new_blocks, args.year, periods, exempt, pending, out_of_scope)
        if i["block_id"] in touched
    ]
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
    Tool("get_today_overview", "今天總覽", "今天總覽數字。只在籠統問現況時用。", None, NoArgs, _today_overview),
    Tool("my_profile", "我的帳號", "目前登入者的帳號、角色與權限。", None, NoArgs, _my_profile),
    Tool("list_my_pages", "可進入的頁面", "目前可進入的功能頁與網址。", None, NoArgs, _my_pages),
    Tool("search_help", "操作說明", "查操作步驟。問怎麼做、如何、在哪裡、忘記時先用。", None, HelpArgs, _search_help),
    Tool("describe_schema", "可查檢視", "列出可查的助理檢視與欄位。寫 SQL 前先呼叫。", None, SchemaArgs, _describe_schema),
    Tool("run_readonly_sql", "唯讀 SQL", "對助理檢視執行一句 SELECT。具名工具答不到時才用。", None, SqlArgs, _run_readonly_sql),
    Tool("list_fuels", "燃料清單", "燃料名稱、類別與是否需排大修。", "power.unit.manage", NoArgs, _list_fuels),
    Tool("list_management_units", "管理單位清單", "管理單位名稱、種類、所屬與機組數。問電廠時用 scope=plant（預設）；問管理單位用 scope=all；問購電整合用 scope=purchase；問總管理處用 scope=office。國營電廠 ownership=own 且 scope=plant，民營電廠 ownership=ipp 且 scope=plant。", "power.unit.manage", ManagementArgs, _list_management_units),
    Tool("list_units", "虛擬機組清單", "依管理單位、燃料、名稱、狀態查虛擬機組數量、容量與狀態。", "power.unit.manage", UnitArgs, _list_units),
    Tool("list_outage_years", "大修排程年度", "已建立的大修年度與版本數。", "power.outage.view", NoArgs, _outage_years),
    Tool("outage_log", "大修版本紀錄", "某年度最近的 commit 與說明。", "power.outage.view", LogArgs, _outage_log),
    Tool("outage_commit_detail", "版本變更內容", "某版本相對上一版改了哪些方塊。", "power.outage.view", CommitArgs, _outage_commit),
    Tool("outage_diff", "版本差異", "比較兩個版本的大修方塊差異。", "power.outage.view", DiffArgs, _outage_diff),
    Tool("outage_refs", "分支與標籤", "某年度的分支與標籤。", "power.outage.view", YearArgs, _outage_refs),
    Tool("outage_blocks", "大修方塊", "某年度版本的大修方塊，可依機組與日期篩選。", "power.outage.view", BlockArgs, _outage_blocks),
    Tool("outage_units_for_year", "年度實體機組", "某年度需排大修的自有電廠實體機組與台數。", "power.outage.view", YearArgs, _outage_units),
    Tool("outage_reserve", "備轉容量率", "某年度備轉容量率、最低日與低於門檻的日子。", "power.outage.view", ReserveArgs, _outage_reserve),
    Tool("my_outage_workspace", "我的工作區", "本人工作區狀態與未提交變更。", "power.outage.view", YearArgs, _my_workspace),
    Tool("propose_management", "管理單位變更預覽", "新增或修改管理單位。新增立刻呼叫並只帶已說欄位。", "power.unit.manage", ManagementProposeArgs, _propose_management, form_draft=True, form_subjects=("管理單位", "電廠")),
    Tool("propose_unit", "虛擬機組變更預覽", "新增或修改虛擬機組。新增立刻呼叫並只帶已說欄位。", "power.unit.manage", UnitProposeArgs, _propose_unit, form_draft=True, form_subjects=("機組", "虛擬機組")),
    Tool("propose_fuel", "燃料變更預覽", "新增或修改燃料的確認預覽。", "power.unit.manage", FuelProposeArgs, _propose_fuel),
    Tool("propose_outage_block", "大修方塊變更預覽", "工作區新增大修方塊、移動或刪除。起迄日不明先問。", "power.outage.edit", OutageProposeArgs, _propose_outage),
    Tool("list_users", "帳號清單", "系統帳號、角色與啟用狀態。", "admin.users", NoArgs, _list_users),
    Tool("list_roles", "角色清單", "角色與帳號數、權限數。", "admin.users", NoArgs, _list_roles),
    Tool("role_permissions", "角色權限", "某個角色的權限。", "admin.users", RoleArgs, _role_permissions),
    Tool("audit_search", "稽核紀錄", "近 90 天稽核紀錄。", "admin.users", AuditArgs, _audit_search),
    Tool("list_api_keys", "API KEY 清單", "API KEY 名稱、前綴、狀態與到期日。", "admin.api_keys", NoArgs, _list_api_keys),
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
    elif tool.name == "propose_management":
        if not dumped.get("plant"):
            missing.append("管理單位")
        else:
            grounded_fields.append(("管理單位", dumped["plant"]))
        if dumped.get("management_name"):
            grounded_fields.append(("管理單位名稱", dumped["management_name"]))
        if dumped.get("management_code"):
            grounded_fields.append(("管理單位代碼", dumped["management_code"]))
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
    if tool.name in {"propose_management", "propose_unit"}:
        return getattr(args, "action", None) == "update"
    return False


def allowed_tools(permissions: set[str]) -> list[Tool]:
    return [t for t in TOOLS if t.permission is None or t.permission in permissions]


_ALWAYS_TOOLS = frozenset({"get_today_overview", "my_profile", "list_my_pages", "search_help"})
_TOOL_HINTS: tuple[tuple[re.Pattern[str], frozenset[str]], ...] = (
    (re.compile(r"怎麼|如何|怎樣|步驟|忘記|在哪|要去哪|可以做什麼"), frozenset({"search_help", "list_my_pages"})),
    (re.compile(r"SQL|交叉|彙總|匯總|統計|JOIN|join|占比|比例"), frozenset({"describe_schema", "run_readonly_sql"})),
    (re.compile(r"燃料"), frozenset({"list_fuels", "propose_fuel", "list_units"})),
    (re.compile(r"管理單位|電廠|總管理處|國營|民營|自有|IPP|購電"), frozenset({"list_management_units", "propose_management", "list_units"})),
    (re.compile(r"機組|容量|商轉|除役|GDIS|GDIS同步"), frozenset({"list_units", "list_management_units", "propose_unit", "list_fuels"})),
    (re.compile(r"大修|排程|方塊|檢修|備轉|分支|標籤|commit|合併|版本|工作區"), frozenset({
        "list_outage_years", "outage_log", "outage_commit_detail", "outage_diff", "outage_refs",
        "outage_blocks", "outage_units_for_year", "outage_reserve", "my_outage_workspace", "propose_outage_block",
    })),
    (re.compile(r"帳號|角色|權限|稽核"), frozenset({"list_users", "list_roles", "role_permissions", "audit_search"})),
    (re.compile(r"API\s*KEY|金鑰"), frozenset({"list_api_keys"})),
    (re.compile(r"新增|建立|修改|刪除"), frozenset({
        "propose_management", "propose_unit", "propose_fuel", "propose_outage_block", "search_help",
    })),
)


def tools_for_question(question: str, permissions: set[str]) -> list[Tool]:
    allowed = allowed_tools(permissions)
    text = question or ""
    wanted = set(_ALWAYS_TOOLS)
    matched = False
    for pattern, names in _TOOL_HINTS:
        if pattern.search(text):
            wanted |= names
            matched = True
    if not matched:
        return allowed
    picked = [t for t in allowed if t.name in wanted]
    return picked or allowed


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
        return json.dumps(_compact_for_model(self.payload), ensure_ascii=False, default=str, separators=(",", ":"))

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
        shown = rows[:limit]
        row_count = out.total if out.total is not None else len(rows)
        payload["row_count"] = row_count
        payload["truncated"] = row_count > len(shown)
        payload["rows"] = shown
        if out.columns:
            card = {
                "kind": "table",
                "title": out.card_title or tool.title,
                "columns": [{"key": k, "label": label} for k, label in out.columns],
                "rows": shown,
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
