"""讀取簡易 xlsx 工作表（第一列為欄名）。不依賴 openpyxl。"""
from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET
from io import BytesIO
from typing import Union

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _colrow(cell_ref: str) -> tuple[int, int]:
    col = "".join(c for c in cell_ref if c.isalpha())
    row = int("".join(c for c in cell_ref if c.isdigit()))
    n = 0
    for ch in col:
        n = n * 26 + (ord(ch.upper()) - 64)
    return n, row


def _shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    out: list[str] = []
    for si in root.findall("m:si", NS):
        out.append("".join(t.text or "" for t in si.findall(".//m:t", NS)))
    return out


def _sheet_path(zf: zipfile.ZipFile) -> str:
    names = [n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
    if not names:
        raise ValueError("XLSX_NO_SHEET")
    return sorted(names)[0]


def read_xlsx_table(source: Union[str, bytes]) -> list[dict]:
    raw = source if isinstance(source, bytes) else open(source, "rb").read()
    try:
        zf = zipfile.ZipFile(BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError("XLSX_INVALID") from exc
    with zf:
        shared = _shared_strings(zf)
        root = ET.fromstring(zf.read(_sheet_path(zf)))
        cells: dict[int, dict[int, str | None]] = {}
        max_r = max_c = 0
        for cell in root.findall("m:sheetData/m:row/m:c", NS):
            ref = cell.attrib.get("r")
            if not ref:
                continue
            col, row = _colrow(ref)
            max_r = max(max_r, row)
            max_c = max(max_c, col)
            value_el = cell.find("m:v", NS)
            val: str | None = None
            if cell.attrib.get("t") == "s" and value_el is not None and value_el.text is not None:
                val = shared[int(value_el.text)]
            elif value_el is not None:
                val = value_el.text
            cells.setdefault(row, {})[col] = val
    if max_r < 1:
        raise ValueError("XLSX_EMPTY")
    header = [str(cells.get(1, {}).get(c) or "").strip() for c in range(1, max_c + 1)]
    if not any(header):
        raise ValueError("XLSX_EMPTY")
    rows: list[dict] = []
    for r in range(2, max_r + 1):
        item = {}
        empty = True
        for c, name in enumerate(header, start=1):
            if not name:
                continue
            val = cells.get(r, {}).get(c)
            if val not in (None, ""):
                empty = False
            item[name] = val
        if not empty:
            rows.append(item)
    return rows
