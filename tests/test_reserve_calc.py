from repository.reserve_calc import compute

YEAR = 2027
GAS = [{"effective_from": "2020-01-01", "effective_to": None, "status": "commercial", "capacity_mw": 500, "outage_exempt": False}]
WIND = [{"effective_from": "2020-01-01", "effective_to": None, "status": "commercial", "capacity_mw": 80, "outage_exempt": True}]
HALF = [
    {
        "effective_from": "2027-01-01",
        "effective_to": "2027-07-01",
        "status": "test",
        "capacity_mw": 300,
        "outage_exempt": False,
    }
]


def scenario(**part):
    base = {
        "scenario_id": 1,
        "name": "基準",
        "default_threshold_pct": 10,
        "demand": [
            {
                "effective_from": "2027-01-01",
                "effective_to": "2028-01-01",
                "day_load_mw": 1000,
                "night_load_mw": 800,
                "day_solar_mw": 200,
                "night_solar_mw": 0,
                "day_wind_mw": 50,
                "night_wind_mw": 40,
            }
        ],
    }
    base.update(part)
    return base


def blk(unit, start, end, mw=None):
    return {"block_id": "b1", "unit_id": unit, "start": start, "end": end, "outage_mw": mw, "note": ""}


def day_of(result, iso):
    return next(d for d in result["days"] if d["date"] == iso)


def test_full_outage_and_partial():
    units = {1: GAS, 2: HALF}
    full = compute(YEAR, scenario(), [blk(1, "2027-03-01", "2027-03-03")], units)
    d = day_of(full, "2027-03-01")
    # 機組可用：3/1 時 u2 仍在，500 全停後剩 300；光電 200、風力 50
    assert d["day"]["units_mw"] == 300
    assert d["outages"][0]["full"] is True
    assert d["outages"][0]["deducted_mw"] == 500
    # supply day = 300+200+50=550, load 1000, rate = -45
    assert d["day"]["supply"] == 550
    assert d["day"]["rate"] == -45.0

    partial = compute(YEAR, scenario(), [blk(1, "2027-03-01", "2027-03-02", mw=120)], units)
    p = day_of(partial, "2027-03-01")
    assert p["day"]["units_mw"] == 680  # 500-120+300
    assert p["outages"][0]["full"] is False
    assert p["outages"][0]["deducted_mw"] == 120


def test_exempt_and_pending_excluded():
    units = {1: GAS, 3: WIND, 4: GAS}
    result = compute(YEAR, scenario(), [], units, pending={4})
    d = day_of(result, "2027-06-01")
    assert d["day"]["units_mw"] == 500
    assert d["outages"] == []


def test_missing_load_and_adjustment_blocks():
    sc = scenario(
        demand=[
            {
                "effective_from": "2027-01-01",
                "effective_to": "2027-02-01",
                "day_load_mw": 1000,
                "night_load_mw": 800,
                "day_solar_mw": 0,
                "night_solar_mw": 0,
                "day_wind_mw": 0,
                "night_wind_mw": 0,
            }
        ],
    )
    adjustments = [
        {
            "adj_id": "a1",
            "name": "民營",
            "start": "2027-01-01",
            "end": "2027-01-16",
            "day_mw": 100,
            "night_mw": -20,
            "note": "",
        }
    ]
    result = compute(YEAR, sc, [], {1: GAS}, adjustments=adjustments)
    jan = day_of(result, "2027-01-10")
    assert jan["missing"] is False
    assert jan["day"]["adjustments"] == [{"name": "民營", "mw": 100}]
    assert jan["night"]["adjustments"] == [{"name": "民營", "mw": -20}]
    later = day_of(result, "2027-01-20")
    assert later["day"]["adjustments"] == []
    missing = day_of(result, "2027-03-01")
    assert missing["missing"] is True
    assert missing["day"] is None
    assert missing["min_rate"] is None
    assert result["summary"]["missing_days"] > 0


def test_default_threshold_and_short():
    sc = scenario(
        demand=[
            {
                "effective_from": "2027-01-01",
                "effective_to": "2028-01-01",
                "day_load_mw": 500,
                "night_load_mw": 500,
                "day_solar_mw": 0,
                "night_solar_mw": 0,
                "day_wind_mw": 0,
                "night_wind_mw": 0,
            }
        ],
        default_threshold_pct=10,
    )
    result = compute(YEAR, sc, [], {1: GAS})
    # supply 500, load 500, rate 0 < 10 → short
    june = day_of(result, "2027-06-01")
    assert june["day"]["rate"] == 0.0
    assert june["short"] is True
    assert june["threshold"] == 10
    july = day_of(result, "2027-07-15")
    assert july["threshold"] == 10
    assert july["day"]["threshold"] == 10
    assert result["summary"]["short_days"] == 365
    assert result["summary"]["min_rate"] == 0.0


def test_first_covering_period_wins():
    units = {
        1: [
            {
                "effective_from": "2027-01-01",
                "effective_to": "2027-07-01",
                "capacity_mw": 500,
                "outage_exempt": False,
            },
            {
                "effective_from": "2027-01-01",
                "effective_to": None,
                "capacity_mw": 200,
                "outage_exempt": False,
            },
        ]
    }
    result = compute(YEAR, scenario(), [], units)
    assert day_of(result, "2027-03-01")["day"]["units_mw"] == 500
    assert day_of(result, "2027-08-01")["day"]["units_mw"] == 200


def test_first_covering_exempt_or_blank_capacity_skips_unit():
    units = {
        1: [
            {
                "effective_from": "2027-01-01",
                "effective_to": "2027-04-01",
                "capacity_mw": 500,
                "outage_exempt": True,
            },
            {
                "effective_from": "2027-01-01",
                "effective_to": None,
                "capacity_mw": 500,
                "outage_exempt": False,
            },
        ],
        2: [
            {
                "effective_from": "2027-01-01",
                "effective_to": "2027-04-01",
                "capacity_mw": None,
                "outage_exempt": False,
            },
            {
                "effective_from": "2027-01-01",
                "effective_to": None,
                "capacity_mw": 300,
                "outage_exempt": False,
            },
        ],
        3: GAS,
    }
    result = compute(YEAR, scenario(), [], units)
    march = day_of(result, "2027-03-01")
    assert march["day"]["units_mw"] == 500
    april = day_of(result, "2027-04-01")
    assert april["day"]["units_mw"] == 1300


def test_outage_list_follows_unit_period_order():
    units = {2: GAS, 1: GAS}
    result = compute(
        YEAR,
        scenario(),
        [blk(1, "2027-03-01", "2027-03-02"), blk(2, "2027-03-01", "2027-03-02")],
        units,
        unit_names={1: "甲", 2: "乙"},
    )
    names = [row["unit_name"] for row in day_of(result, "2027-03-01")["outages"]]
    assert names == ["乙", "甲"]
