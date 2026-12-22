from datetime import date
from io import BytesIO
from zipfile import ZipFile

from repository.gdis_import import build_periods, build_preview, capacity_choice, kw_to_mw, parse_join_bytes
from repository.gdis_store import _validate_payload


def _row(**kwargs):
    base = {
        "factory_id": 1,
        "factory_name": "台中火力發電廠",
        "unit_id": 1,
        "unit_number": "1",
        "unit_name": "台中#1",
        "install_kw": 550000,
        "limit_kw": 550000,
        "status": 1,
        "commercial": date(1992, 1, 1),
        "merge": date(1991, 6, 1),
        "retire": None,
        "type1": 1,
        "type2": 3,
        "type3": 2,
        "type4": None,
        "meter": None,
    }
    base.update(kwargs)
    return base


def test_capacity_prefers_install_then_limit():
    assert capacity_choice(550000, 600000) == (550000, False, "install")
    assert capacity_choice(0, 550000) == (550000, True, "limit")
    assert capacity_choice(0, 0) == (None, True, None)
    assert kw_to_mw(1298150) == 1298.15


def test_periods_split_test_and_commercial():
    periods, reasons = build_periods(date(2020, 1, 1), date(2020, 6, 1), None, True, 10.0, date(2026, 1, 1))
    assert reasons == []
    assert periods == [
        {"effective_from": "2020-01-01", "effective_to": "2020-06-01", "status": "test", "capacity_mw": 10.0},
        {"effective_from": "2020-06-01", "effective_to": None, "status": "commercial", "capacity_mw": 10.0},
    ]


def test_cc_pumped_and_small_green_merge():
    rows = [
        _row(unit_id=11, unit_name="台中GT#1", unit_number="11", type3=22, install_kw=200000, merge=date(2000, 1, 1), commercial=date(2000, 6, 1)),
        _row(unit_id=12, unit_name="台中ST#1", unit_number="12", type3=22, install_kw=100000, merge=date(2000, 1, 1), commercial=date(2000, 6, 1)),
        _row(
            factory_id=80,
            factory_name="大觀發電廠",
            unit_id=21,
            unit_name="大觀二(發)",
            unit_number="511",
            type2=7,
            type3=11,
            install_kw=250000,
        ),
        _row(
            factory_id=81,
            factory_name="大觀抽水(負載)",
            unit_id=22,
            unit_name="大觀二(抽)",
            unit_number="531",
            type2=997,
            type3=16,
            install_kw=250000,
        ),
        _row(unit_id=31, unit_name="中火S", unit_number="551", type2=9, type3=30, install_kw=2120, commercial=date(2012, 1, 1), merge=date(2011, 1, 1)),
        _row(
            factory_id=1355,
            factory_name="台灣電力股份有限公司再生能源處",
            unit_id=32,
            unit_name="中火S_小額綠電",
            unit_number="85615",
            type1=2,
            type2=2012,
            type3=3026,
            install_kw=2120,
        ),
        _row(factory_id=9, factory_name="民營電廠", unit_id=99, unit_name="民營#1", type3=26, install_kw=100000),
    ]
    preview = build_preview(rows, {}, baseline=date(2026, 12, 21))
    names = {u["unit_name"]: u for u in preview["units"]}
    assert preview["unit_count"] == 3
    assert names["台中CC#1"]["capacity_mw"] == 300
    assert names["台中CC#1"]["fuel_code"] == "gas"
    assert names["台中CC#1"]["unit_code"] == "11"
    assert "operating_type" not in names["台中CC#1"]
    assert names["大觀二抽蓄"]["plant_code"] == "DAGUAN"
    assert names["大觀二抽蓄"]["unit_code"] == "511"
    assert names["中火S"]["plant_code"] == "DRE"
    assert names["中火S"]["unit_code"] == "551"
    roles = {link["gdis_unit_id"]: link["link_role"] for link in preview["links"]}
    assert roles[11] == "C" and roles[12] == "C"
    assert roles[22] == "L" and roles[32] == "K"
    assert 99 not in roles
    _validate_payload(preview)


def test_renewable_and_hydro_follow_manager_not_gdis_factory():
    rows = [
        _row(
            factory_id=10,
            factory_name="台中火力發電廠",
            unit_id=41,
            unit_name="中火S",
            unit_number="551",
            type2=9,
            type3=30,
            install_kw=2120,
        ),
        _row(
            factory_id=11,
            factory_name="高雄保寧太陽能",
            unit_id=42,
            unit_name="保寧S",
            unit_number="1205",
            type2=9,
            type3=30,
            install_kw=709,
        ),
        _row(
            factory_id=12,
            factory_name="北山發電廠",
            unit_id=43,
            unit_name="北山",
            unit_number="206",
            type2=7,
            type3=3011,
            type4=4005,
            install_kw=4320,
        ),
        _row(
            factory_id=13,
            factory_name="后里發電廠",
            unit_id=44,
            unit_name="后里",
            unit_number="204",
            type2=7,
            type3=3011,
            type4=4005,
            install_kw=950,
        ),
        _row(
            factory_id=14,
            factory_name="后里E/S",
            unit_id=45,
            unit_name="后里S",
            unit_number="565",
            type2=9,
            type3=30,
            install_kw=91,
        ),
        _row(
            factory_id=15,
            factory_name="東興發電廠",
            unit_id=46,
            unit_name="東興",
            unit_number="215",
            type2=7,
            type3=3011,
            type4=4005,
            install_kw=800,
        ),
        _row(
            factory_id=16,
            factory_name="東興淨水廠太陽能",
            unit_id=47,
            unit_name="東興淨水場S",
            unit_number="1218",
            type2=9,
            type3=30,
            install_kw=737,
        ),
        _row(
            factory_id=1,
            factory_name="台中火力發電廠",
            unit_id=48,
            unit_name="台中#1",
            unit_number="1",
            type3=2,
            install_kw=550000,
        ),
    ]
    preview = build_preview(rows, {}, baseline=date(2026, 12, 21))
    names = {u["unit_name"]: u for u in preview["units"]}
    assert names["中火S"]["plant_code"] == "DRE"
    assert names["保寧S"]["plant_code"] == "DRE"
    assert names["后里S"]["plant_code"] == "DRE"
    assert names["東興淨水場S"]["plant_code"] == "DRE"
    assert names["北山"]["plant_code"] == "MINGTAN"
    assert names["后里"]["plant_code"] == "DAJIA"
    assert names["東興"]["plant_code"] == "EAST"
    assert names["台中#1"]["plant_code"] == "TAICHUNG"
    assert names["台中#1"]["unit_code"] == "1"
    assert names["東興"]["unit_code"] == "215"
    plants = {p["plant_code"]: p for p in preview["plants"]}
    assert plants["DRE"]["plant_name"] == "再生能源處"
    assert plants["MINGTAN"]["plant_name"] == "明潭發電廠"
    _validate_payload(preview)


def test_storage_units_follow_power_supply_department():
    rows = [
        _row(
            factory_id=3980,
            factory_name="彰濱光儲",
            unit_id=51,
            unit_name="彰濱光儲_發電",
            unit_number="50005",
            type2=2008,
            type3=10006,
            install_kw=12000,
        ),
        _row(
            factory_id=3980,
            factory_name="彰濱光儲",
            unit_id=52,
            unit_name="彰濱光儲_用電",
            unit_number="50005",
            type2=2010,
            type3=10008,
            install_kw=12000,
        ),
        _row(
            factory_id=2038,
            factory_name="冬山儲能_發電",
            unit_id=53,
            unit_name="冬山儲能_發電",
            unit_number="50004",
            type2=2008,
            type3=10006,
            install_kw=55000,
        ),
        _row(
            factory_id=2037,
            factory_name="冬山儲能_用電",
            unit_id=54,
            unit_name="冬山儲能_用電",
            unit_number="50004",
            type2=2010,
            type3=10008,
            install_kw=55000,
        ),
        _row(
            factory_id=2036,
            factory_name="龍潭儲能_發電",
            unit_id=55,
            unit_name="龍潭儲能_發電",
            unit_number="50003",
            type2=2008,
            type3=10006,
            install_kw=60000,
        ),
        _row(
            factory_id=2034,
            factory_name="路園儲能_發電",
            unit_id=56,
            unit_name="路園儲能_發電",
            unit_number="50002",
            type2=2008,
            type3=10006,
            install_kw=16200,
        ),
        _row(
            factory_id=1349,
            factory_name="台南鹽田儲能",
            unit_id=57,
            unit_name="台南鹽田_發電",
            unit_number="50001",
            type2=2008,
            type3=10006,
            install_kw=20000,
        ),
        _row(
            factory_id=964,
            factory_name="彰濱光儲",
            unit_id=58,
            unit_name="彰濱光儲S",
            unit_number="1231",
            type2=9,
            type3=30,
            install_kw=1000,
        ),
    ]
    preview = build_preview(rows, {}, baseline=date(2026, 12, 21))
    names = {u["unit_name"]: u for u in preview["units"]}
    assert names["彰濱光儲"]["plant_code"] == "DPS"
    assert names["彰濱光儲"]["unit_code"] == "50005"
    assert names["冬山儲能"]["plant_code"] == "DPS"
    assert names["冬山儲能"]["unit_code"] == "50004"
    assert names["龍潭儲能"]["plant_code"] == "DPS"
    assert names["龍潭儲能"]["unit_code"] == "50003"
    assert names["路園儲能"]["plant_code"] == "DPS"
    assert names["路園儲能"]["unit_code"] == "50002"
    assert names["台南鹽田"]["plant_code"] == "DPS"
    assert names["台南鹽田"]["unit_code"] == "50001"
    assert names["彰濱光儲S"]["plant_code"] == "DRE"
    assert names["彰濱光儲S"]["unit_code"] == "1231"
    plants = {p["plant_code"]: p for p in preview["plants"]}
    assert plants["DPS"]["plant_name"] == "供電處"
    assert plants["DPS"]["unit_count"] == 5
    assert "CHANGBINBESS" not in plants
    assert "DONGSHAN" not in plants
    _validate_payload(preview)


def test_limit_capacity_marks_review():
    preview = build_preview(
        [_row(install_kw=0, limit_kw=550000, unit_name="台中#1")],
        {},
        baseline=date(2026, 12, 21),
    )
    unit = preview["units"][0]
    assert unit["capacity_mw"] == 550
    assert unit["review_pending"] is True
    assert "容量改用 UnitLimit" in unit["review_reasons"]


def _xlsx(headers: list[str], rows: list[list[str]]) -> bytes:
    shared = headers + [c for row in rows for c in row]
    sst = "".join(f"<si><t>{v}</t></si>" for v in shared)
    def cell(col: int, row: int, idx: int) -> str:
        return f'<c r="{chr(64+col)}{row}" t="s"><v>{idx}</v></c>'
    sheet_rows = ['<row r="1">' + "".join(cell(i, 1, i - 1) for i in range(1, len(headers) + 1)) + "</row>"]
    cursor = len(headers)
    for r, row in enumerate(rows, start=2):
        sheet_rows.append(
            f'<row r="{r}">' + "".join(cell(i, r, cursor + i - 1) for i in range(1, len(row) + 1)) + "</row>"
        )
        cursor += len(row)
    buf = BytesIO()
    with ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"></Types>')
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="s" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            f'<?xml version="1.0"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{sst}</sst>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            + "".join(sheet_rows)
            + "</sheetData></worksheet>",
        )
    return buf.getvalue()


def test_parse_join_xlsx_headers():
    headers = [
        "FactoryID", "FactoryName", "UnitID", "UnitName", "UnitInstall", "UnitLimit",
        "UnitStatus", "UnitType1", "UnitType2", "UnitType3", "UnitType4",
    ]
    data = _xlsx(headers, [["1", "台中火力發電廠", "10", "台中#3", "550000", "550000", "1", "1", "3", "2", ""]])
    rows = parse_join_bytes(data)
    assert rows[0]["unit_name"] == "台中#3"
    assert rows[0]["install_kw"] == 550000
