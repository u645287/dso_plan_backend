"""助理 SQL 守衛：只允許對已授權檢視做單句唯讀查詢。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from assistant.schema_catalog import PHYSICAL_TABLES, VIEWS

_ALL_VIEWS = frozenset(v["name"] for v in VIEWS)
_SECRET_COLS = frozenset(
    {"password_hash", "key_hash", "token_hash", "refresh_token", "raw_key", "api_key", "secret", "jti"}
)
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FORBIDDEN = re.compile(
    r"\b(?:insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|execute|"
    r"call|do|set|reset|lock|vacuum|analyze|listen|notify|prepare|deallocate|declare|"
    r"fetch|move|close|discard|reindex|cluster|comment|security|owner|into|returning|"
    r"merge|replace|load|refresh|checkpoint)\b",
    re.I,
)
_DANGEROUS_FN = re.compile(
    r"\b(?:pg_read_file|pg_write_file|pg_ls_dir|pg_sleep|lo_import|lo_export|dblink|"
    r"current_setting|set_config|txid_current|query_to_xml)\b",
    re.I,
)


class SqlGuardError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class GuardedSql:
    sql: str
    views: tuple[str, ...]


def _strip_literals(sql: str) -> str:
    out = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            out.append(" ")
            continue
        if ch in {"'", '"'}:
            quote = ch
            i += 1
            while i < n:
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" ")
            continue
        if ch == "$":
            m = re.match(r"\$[A-Za-z0-9_]*\$", sql[i:])
            if m:
                tag = m.group(0)
                i += len(tag)
                end = sql.find(tag, i)
                i = n if end < 0 else end + len(tag)
                out.append(" ")
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _cte_names(stripped: str) -> set[str]:
    names = set()
    for m in re.finditer(r"\b(?:with|,)\s+([A-Za-z_][A-Za-z0-9_]*)\s+as\s*\(", stripped, re.I):
        names.add(m.group(1).lower())
    return names


def check(sql: str, allowed: frozenset[str], *, limit: int) -> GuardedSql:
    raw = (sql or "").strip()
    if not raw:
        raise SqlGuardError("SQL_EMPTY", "請提供一句 SELECT。")
    stripped = _strip_literals(raw).strip().rstrip(";").strip()
    if ":" in stripped.replace("::", ""):
        raise SqlGuardError("SQL_FORBIDDEN", "SQL 不可使用綁參。請把值直接寫在條件裡。")
    if not stripped:
        raise SqlGuardError("SQL_EMPTY", "請提供一句 SELECT。")
    if ";" in stripped:
        raise SqlGuardError("SQL_FORBIDDEN", "一次只能送一句查詢。")
    head = stripped.split(None, 1)[0].lower()
    if head not in {"select", "with"}:
        raise SqlGuardError("SQL_FORBIDDEN", "只允許 SELECT 或 WITH 查詢。")
    if _FORBIDDEN.search(stripped):
        raise SqlGuardError("SQL_FORBIDDEN", "查詢含有不允許的寫入或管理語句。")
    if _DANGEROUS_FN.search(stripped):
        raise SqlGuardError("SQL_FORBIDDEN", "查詢含有不允許的函式。")
    if re.search(r"\b(?:pg_catalog|information_schema|pg_toast)\b", stripped, re.I):
        raise SqlGuardError("SQL_FORBIDDEN", "不可查系統目錄。")

    tokens = [t.lower() for t in _IDENT.findall(stripped)]
    if any(t.startswith("pg_") for t in tokens):
        raise SqlGuardError("SQL_FORBIDDEN", "不可查系統物件。")
    blocked = [t for t in tokens if t in PHYSICAL_TABLES]
    if blocked:
        raise SqlGuardError("SQL_FORBIDDEN", "只能查助理檢視，不可直接查實體表。")
    if any(t in _SECRET_COLS or t.endswith("_hash") for t in tokens):
        raise SqlGuardError("SQL_FORBIDDEN", "不可查詢敏感欄位。")

    ctes = _cte_names(stripped)
    used_views = []
    for token in tokens:
        if token in _ALL_VIEWS:
            if token not in allowed:
                raise SqlGuardError("SQL_DENIED", f"你沒有查詢 {token} 的權限。")
            if token not in used_views:
                used_views.append(token)
        elif token.startswith("assistant_") and token not in ctes:
            raise SqlGuardError("SQL_DENIED", f"沒有名為 {token} 的可查檢視。")
    if not used_views:
        raise SqlGuardError("SQL_FORBIDDEN", "查詢必須使用你有權限的助理檢視。請先 describe_schema。")

    inner = raw.strip().rstrip(";").strip()
    cap = max(int(limit), 1)
    wrapped = f"SELECT * FROM ({inner}) AS assistant_q LIMIT {cap}"
    return GuardedSql(wrapped, tuple(used_views))
