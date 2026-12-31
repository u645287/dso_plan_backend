import time

from database.manager import db_manager

_MENU_TTL = 30.0
_menu_rows: tuple[float, list[dict]] | None = None


def _permitted(row: dict, allowed: set[str]) -> bool:
    name = row.get("permission_name")
    return not name or name in allowed


def _node(row: dict, children_map: dict[str, list[dict]], allowed: set[str]) -> dict | None:
    kids = sorted(
        children_map.get(row["menu_key"], []),
        key=lambda r: (r.get("sort_order") or 0, r.get("menu_key") or ""),
    )
    children = []
    for kid in kids:
        child = _node(kid, children_map, allowed)
        if child:
            children.append(child)
    if not _permitted(row, allowed):
        return None
    is_leaf = not children and bool(row.get("path"))
    if not is_leaf and not children:
        return None
    return {
        "menu_key": row["menu_key"],
        "parent_key": row.get("parent_key"),
        "menu_name": row["menu_name"],
        "path": row.get("path"),
        "section_code": row["section_code"],
        "permission_name": row.get("permission_name"),
        "sort_order": int(row.get("sort_order") or 0),
        "children": children,
    }


async def _menu_rows_cached() -> list[dict]:
    global _menu_rows
    now = time.monotonic()
    if _menu_rows and now - _menu_rows[0] < _MENU_TTL:
        return _menu_rows[1]
    rows = await db_manager.aquery(
        """
        SELECT menu_key, parent_key, menu_name, path, section_code, permission_name, sort_order
        FROM menu
        ORDER BY sort_order, menu_key
        """
    )
    _menu_rows = (now, rows)
    return rows


async def alist_menus_for_permissions(permissions: list[str], role_code: str) -> list[dict]:
    rows = await _menu_rows_cached()
    allowed = set(permissions or [])
    children_map: dict[str, list[dict]] = {}
    tops: list[dict] = []
    for row in rows:
        parent = row.get("parent_key")
        if parent:
            children_map.setdefault(parent, []).append(row)
        else:
            tops.append(row)
    tops.sort(key=lambda r: (r.get("sort_order") or 0, r.get("menu_key") or ""))
    out: list[dict] = []
    for top in tops:
        node = _node(top, children_map, allowed)
        if node:
            out.append(node)
    return out
