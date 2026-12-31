"""依 GDIS 分類判定對照角色。畫面只顯示，不開放人工改角色。"""
from __future__ import annotations

from typing import Optional

from repository.gdis_query import _connect, gdis_status

LOAD_TYPE3S = frozenset({16, 3023, 10008})
CC_TYPE3S = frozenset({22, 28})
LOAD_TYPE3_NAMES = frozenset({"抽蓄負載", "電池購電負載", "電池自有負載"})
TRANSFER_TYPE1 = frozenset({2, 3})
PROVISIONAL_TYPE1 = 9999

ROLE_LABELS = {
    "B": "發電",
    "C": "複循環組件",
    "L": "用電",
    "K": "轉直供",
    "T": "暫定",
}


def link_role_of(row: dict) -> str:
    t3 = int(row["unit_type3"]) if row.get("unit_type3") not in (None, "") else None
    t1 = int(row["unit_type1"]) if row.get("unit_type1") not in (None, "") else None
    name = str(row.get("type3_name") or "")
    if t1 == PROVISIONAL_TYPE1:
        return "T"
    if t3 in LOAD_TYPE3S or name in LOAD_TYPE3_NAMES:
        return "L"
    if t1 in TRANSFER_TYPE1:
        return "K"
    if t3 in CC_TYPE3S or name == "複循環":
        return "C"
    return "B"


def fetch_gdis_unit_meta(gdis_unit_id: int) -> Optional[dict]:
    status = gdis_status()
    if not status["configured"]:
        raise ValueError("GDIS_NOT_CONFIGURED")
    conn = _connect()
    cur = conn.cursor(as_dict=True)
    cur.execute(
        """
        SELECT u.UnitID AS gdis_unit_id, u.UnitNumber AS gdis_unit_number, u.UnitName AS gdis_unit_name,
               u.UnitType1 AS unit_type1, u.UnitType2 AS unit_type2,
               u.UnitType3 AS unit_type3, u.UnitType4 AS unit_type4,
               t3.UnitTypeName AS type3_name
        FROM T_Units u
        LEFT JOIN T_UnitTypes3 t3 ON t3.UnitTypeID = u.UnitType3
        WHERE u.UnitID = %s
        """,
        (int(gdis_unit_id),),
    )
    row = cur.fetchone()
    if not row:
        return None
    number = row.get("gdis_unit_number")
    number = None if number in (None, "") else str(number).strip()
    name = None if row.get("gdis_unit_name") in (None, "") else str(row.get("gdis_unit_name"))
    return {**row, "gdis_unit_number": number, "gdis_unit_name": name, "gdis_unit_id": int(row["gdis_unit_id"])}
