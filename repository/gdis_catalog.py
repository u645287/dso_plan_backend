"""GDIS 分類代碼與電廠歸戶對照。未知代碼不猜測。"""
from __future__ import annotations

import re
from typing import Optional

# 第三層自有代碼（含轉供自有、用電方向）
OWN_TYPE3 = frozenset(
    {
        1, 2, 3, 11, 16, 21, 22, 23, 24, 27, 30, 41, 50, 3011,
        3024, 3026, 3032, 10006, 10008, 10011,
    }
)
LOAD_TYPE3 = frozenset({16, 10008})
CONTRACT_TYPE3 = frozenset({3024, 3026, 3032, 10011})

# (type1, type2, type3, type4 or 0) -> group_kind, ownership, fuel_code, is_load
# group_kind 只供匯入歸併（複循環、抽蓄、儲能），不寫入機組主檔。
# type4=0 代表該路徑沒有第四層
PATHS: dict[tuple[int, int, int, int], tuple[Optional[str], Optional[str], Optional[str], bool]] = {
    (1, 1, 21, 0): ("nuclear", "own", "nuclear", False),
    (1, 3, 1, 0): ("oil_steam", "own", "oil", False),
    (1, 3, 2, 0): ("coal_steam", "own", "coal", False),
    (1, 3, 3, 0): ("gas_steam", "own", "gas", False),
    (1, 3, 22, 0): ("ccgt", "own", "gas", False),
    (1, 3, 23, 0): ("gt", "own", "oil", False),
    (1, 3, 24, 0): ("diesel", "own", "oil", False),
    (1, 3, 25, 0): ("cogen", "ipp", "cogen", False),
    (1, 3, 25, 4001): ("cogen", "ipp", "cogen", False),
    (1, 3, 25, 4002): ("cogen", "ipp", "cogen", False),
    (1, 3, 25, 4003): ("cogen", "ipp", "cogen", False),
    (1, 3, 25, 4004): ("cogen", "ipp", "cogen", False),
    (1, 3, 25, 10002): ("cogen", "ipp", "cogen", False),
    (1, 3, 26, 0): ("coal_steam", "ipp", "coal", False),
    (1, 3, 28, 0): ("ccgt", "ipp", "gas", False),
    (1, 3, 50, 0): ("gt", "own", "gas", False),
    (1, 6, 27, 4008): ("wind", "own", "wind", False),
    (1, 6, 27, 4009): ("wind", "own", "wind", False),
    (1, 6, 29, 4010): ("wind", "ipp", "wind", False),
    (1, 6, 29, 4011): ("wind", "ipp", "wind", False),
    (1, 7, 11, 0): ("pumped", "own", "pumped_storage", False),
    (1, 7, 15, 0): ("hydro", "ipp", "hydro", False),
    (1, 7, 3011, 4005): ("hydro", "own", "hydro", False),
    (1, 7, 3011, 4006): ("hydro", "own", "hydro", False),
    (1, 7, 3011, 4007): ("hydro", "own", "hydro", False),
    (1, 9, 30, 0): ("solar", "own", "solar", False),
    (1, 9, 31, 0): ("solar", "ipp", "solar", False),
    (1, 10, 41, 0): ("geo", "own", "geothermal", False),
    (1, 10, 42, 0): ("geo", "ipp", "geothermal", False),
    (1, 12, 32, 0): ("biomass", "ipp", "biomass", False),
    (1, 997, 16, 0): ("pumped", "own", "pumped_storage", True),
    (1, 2008, 3021, 0): ("storage", "ipp", "bess", False),
    (1, 2008, 10006, 0): ("storage", "own", "bess", False),
    (1, 2010, 3023, 0): ("storage", "ipp", "bess", True),
    (1, 2010, 10008, 0): ("storage", "own", "bess", True),
    (1, 10003, 10010, 0): ("waste", "ipp", "waste", False),
    (2, 2011, 3024, 4012): ("wind", "own", "wind", False),
    (2, 2011, 3024, 4013): ("wind", "own", "wind", False),
    (2, 2011, 3025, 4014): ("wind", "ipp", "wind", False),
    (2, 2011, 3025, 4015): ("wind", "ipp", "wind", False),
    (2, 2012, 3026, 0): ("solar", "own", "solar", False),
    (2, 2012, 3027, 0): ("solar", "ipp", "solar", False),
    (2, 2015, 3032, 0): ("geo", "own", "geothermal", False),
    (2, 2015, 3033, 0): ("geo", "ipp", "geothermal", False),
    (2, 10002, 10009, 10001): ("hydro", "ipp", "hydro", False),
    (2, 10002, 10011, 10003): ("hydro", "own", "hydro", False),
    (2, 10002, 10011, 10004): ("hydro", "own", "hydro", False),
    (3, 2014, 3031, 0): ("solar", "ipp", "solar", False),
    (9999, 9999, 9999, 9999): (None, "ipp", None, False),
    (9999, 99991, 999912, 9999122): ("wind", "ipp", "wind", False),
    (9999, 99992, 999922, 0): ("solar", "ipp", "solar", False),
    (9999, 99993, 999932, 0): ("hydro", "ipp", "hydro", False),
}

TYPE_NAMES: dict[tuple[int, int], tuple[str, Optional[int], Optional[bool]]] = {
    (1, 1): ("公用售電業", None, None),
    (1, 2): ("轉供", None, None),
    (1, 3): ("直供", None, None),
    (1, 9999): ("其他", None, None),
    (2, 1): ("核能", 1, None),
    (2, 3): ("火力", 1, None),
    (2, 6): ("風力", 1, None),
    (2, 7): ("水力", 1, None),
    (2, 9): ("太陽能", 1, None),
    (2, 10): ("地熱", 1, None),
    (2, 12): ("生質能", 1, None),
    (2, 997): ("抽蓄負載", 1, None),
    (2, 2008): ("電池", 1, None),
    (2, 2010): ("電池負載", 1, None),
    (2, 10003): ("廢棄物", 1, None),
    (2, 2011): ("風力", 2, None),
    (2, 2012): ("太陽能", 2, None),
    (2, 2015): ("地熱", 2, None),
    (2, 10002): ("水力", 2, None),
    (2, 2014): ("太陽能", 3, None),
    (3, 1): ("燃油", 3, True),
    (3, 2): ("燃煤", 3, True),
    (3, 3): ("燃氣", 3, True),
    (3, 22): ("複循環", 3, True),
    (3, 23): ("氣渦輪燃油", 3, True),
    (3, 24): ("柴油機", 3, True),
    (3, 50): ("氣渦輪燃氣", 3, True),
    (3, 11): ("抽蓄供電", 7, True),
    (3, 16): ("抽蓄負載", 997, True),
    (3, 21): ("核能", 1, True),
    (3, 27): ("風力自有", 6, True),
    (3, 30): ("太陽能自有", 9, True),
    (3, 41): ("地熱自有", 10, True),
    (3, 3011): ("慣常", 7, True),
    (3, 10006): ("電池自有", 2008, True),
    (3, 10008): ("電池自有負載", 2010, True),
    (3, 3024): ("風力自有", 2011, True),
    (3, 3026): ("太陽能自有", 2012, True),
    (3, 3032): ("地熱自有", 2015, True),
    (3, 10011): ("水力自有", 10002, True),
}

# 管理單位／實體電廠：代碼、慣用名稱、廠名樣式。順序先匹配較具體的樣式。
# 風力、光電、地熱不依 GDIS FACTORY，一律歸再生能源處；水力歸管理電廠；儲能歸供電處。
PLANT_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("NUCLEAR1", "第一核能發電廠", (r"第一核能", r"核一", r"石門\(核一\)")),
    ("NUCLEAR2", "第二核能發電廠", (r"第二核能", r"核二")),
    ("NUCLEAR3", "第三核能發電廠", (r"第三核能", r"核三")),
    ("TAICHUNG", "台中發電廠", (r"台中火力", r"^台中電廠", r"^中火")),
    ("HSINTA", "興達發電廠", (r"興達火力", r"^興達電廠")),
    ("TALIN", "大林發電廠", (r"大林火力",)),
    ("LINKOU", "林口發電廠", (r"林口火力", r"^林口電廠")),
    ("TATAN", "大潭發電廠", (r"大潭火力", r"^大潭電廠")),
    ("TUNGSHIAO", "通霄發電廠", (r"通霄火力",)),
    ("NANPU", "南部發電廠", (r"南部火力",)),
    ("SHENAOO", "深澳發電廠", (r"深澳火力",)),
    ("HSIEHHO", "協和發電廠", (r"協和火力",)),
    ("DRE", "再生能源處", (r"再生能源處",)),
    ("DPS", "供電處", (r"供電處",)),
    ("GUISHAN", "桂山發電廠", (r"桂山發電廠",)),
    ("SHIMEN", "石門發電廠", (r"石門發電廠",)),
    ("ZHUOLAN", "卓蘭發電廠", (r"卓蘭發電廠",)),
    ("DAJIA", "大甲溪發電廠", (r"大甲溪發電廠", r"大甲溪電廠")),
    ("WANDA", "萬大發電廠", (r"萬大發電廠",)),
    ("DAGUAN", "大觀發電廠", (r"大觀發電廠", r"大觀抽水")),
    ("MINGTAN", "明潭發電廠", (r"明潭發電廠", r"明潭抽水")),
    ("GAOPING", "高屏發電廠", (r"高屏發電廠",)),
    ("LANYANG", "蘭陽發電廠", (r"蘭陽發電廠",)),
    ("EAST", "東部發電廠", (r"東部發電廠",)),
    ("PENGCHU", "澎湖發電廠", (r"澎湖火力",)),
    ("TASHAN", "塔山發電廠", (r"塔山火力",)),
)

DRE_FUELS = frozenset({"wind", "solar", "geothermal"})
BESS_FUELS = frozenset({"bess"})
HYDRO_FUELS = frozenset({"hydro", "pumped_storage"})

# 水力案場名稱 → 管理電廠。只在燃料為水力或抽蓄時使用。
HYDRO_MANAGERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("SHIMEN", "石門發電廠", (r"石圳", r"義興", r"石門發電廠", r"^石門$")),
    ("GUISHAN", "桂山發電廠", (r"桂山", r"烏來", r"烏來", r"粗坑", r"軟橋")),
    ("ZHUOLAN", "卓蘭發電廠", (r"卓蘭", r"景山")),
    ("DAJIA", "大甲溪發電廠", (r"德基", r"青山", r"谷關", r"天輪", r"馬鞍", r"社寮", r"社寮", r"后里")),
    ("WANDA", "萬大發電廠", (r"萬大", r"松林")),
    ("DAGUAN", "大觀發電廠", (r"大觀",)),
    ("MINGTAN", "明潭發電廠", (r"明潭", r"水里", r"鉅工", r"北山", r"北山", r"濁水", r"湖山", r"南岸", r"沉砂池", r"跌水")),
    ("GAOPING", "高屏發電廠", (r"竹門", r"竹子門", r"六龜", r"土壟")),
    ("LANYANG", "蘭陽發電廠", (r"天埤", r"天送埤", r"圓山")),
    ("EAST", "東部發電廠", (r"^東興$", r"東興發電廠", r"碧海", r"立霧", r"龍溪", r"龍澗", r"水簾", r"水簾", r"銅門", r"榕樹", r"初英", r"清水", r"清流", r"清流", r"溪口")),
)

# 獨立案場：代碼、慣用名稱、廠名或機組名樣式。較具體的樣式放前面。
SITE_CANON: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("LANYUST", "蘭嶼儲存場太陽能", (r"蘭嶼儲存場", r"儲存場S")),
    ("LANYUS", "蘭嶼太陽能", (r"蘭嶼太陽能", r"^蘭嶼S$")),
    ("LANYU", "蘭嶼發電廠", (r"蘭嶼火力", r"^蘭嶼$")),
    ("TASHANS", "金門塔山太陽能", (r"金門塔山太陽能", r"^塔山S$")),
    ("QUESHAN", "金門鵲山太陽能", (r"鵲山",)),
    ("JINMENWINE", "金門酒廠太陽能", (r"金門酒廠",)),
    ("ZHUSHANS", "珠山太陽能", (r"珠山太陽能", r"^珠山S$")),
    ("ZHUSHAN", "珠山發電廠", (r"珠山火力", r"珠山分廠")),
    ("QIMEIS", "七美太陽能", (r"七美太陽能", r"^七美S$")),
    ("QIMEI", "七美發電廠", (r"七美火力", r"^七美$")),
    ("JIBEI", "吉貝發電廠", (r"吉貝",)),
    ("WANGAN", "望安發電廠", (r"望安",)),
    ("NIAOYU", "鳥嶼發電廠", (r"鳥嶼",)),
    ("HUJING", "虎井發電廠", (r"虎井",)),
    ("LUDAO", "綠島發電廠", (r"綠島",)),
    ("LIUQIU", "琉球發電廠", (r"琉球",)),
    ("DONGYIN", "東引發電廠", (r"東引", r"^馬祖$")),
    ("JIANSHAN", "尖山太陽能", (r"尖山",)),
    ("DEJI", "德基發電廠", (r"德基",)),
    ("QINGSHAN", "青山發電廠", (r"青山",)),
    ("GUGUAN", "谷關發電廠", (r"谷關",)),
    ("TIANLUN", "天輪發電廠", (r"天輪",)),
    ("MAAN", "馬鞍發電廠", (r"馬鞍",)),
    ("SHELIAO", "社寮發電廠", (r"社寮", r"社寮")),
    ("HOULI", "后里發電廠", (r"后里機組", r"^后里$", r"發電處\(后")),
    ("HOULIS", "后里太陽能", (r"后里E/S", r"^后里S$")),
    ("WANDA", "萬大發電廠", (r"^萬大發電廠$", r"^萬大#")),
    ("SONGLIN", "松林發電廠", (r"松林",)),
    ("JUGONG", "鉅工發電廠", (r"鉅工",)),
    ("SHUILI", "水里發電廠", (r"水里",)),
    ("ZHUOLAN", "卓蘭發電廠", (r"^卓蘭發電廠$", r"^卓蘭$")),
    ("JINGSHAN", "景山發電廠", (r"景山",)),
    ("ZHUOLANS", "卓蘭會館太陽能", (r"卓蘭會館", r"^卓蘭S$")),
    ("YUANSHAN", "圓山發電廠", (r"圓山",)),
    ("TIANPI", "天埤發電廠", (r"天埤",)),
    ("WULAI", "烏來發電廠", (r"烏來", r"烏來")),
    ("GUISHAN", "桂山發電廠", (r"桂山機組", r"^桂山$")),
    ("CUKENG", "粗坑發電廠", (r"粗坑",)),
    ("RUANQIAO", "軟橋發電廠", (r"軟橋",)),
    ("YIXING", "義興發電廠", (r"義興", r"石圳聯通管")),
    ("LIWU", "立霧發電廠", (r"立霧",)),
    ("LONGXI", "龍溪發電廠", (r"龍溪",)),
    ("QINGLIU", "清流發電廠", (r"清流", r"清流")),
    ("LONGJIAN", "龍澗發電廠", (r"龍澗",)),
    ("TONGMEN", "銅門發電廠", (r"銅門",)),
    ("RONGSHU", "榕樹發電廠", (r"榕樹",)),
    ("CHUYING", "初英發電廠", (r"初英",)),
    ("QINGSHUI", "清水發電廠", (r"清水機組", r"^清水$")),
    ("XIKOU", "溪口發電廠", (r"溪口",)),
    ("SHUILIAN", "水簾發電廠", (r"水簾", r"水簾")),
    ("BIHAI", "碧海發電廠", (r"碧海",)),
    ("BEISHAN", "北山發電廠", (r"北山", r"北山")),
    ("HUSHAN", "湖山發電廠", (r"湖山",)),
    ("NANAN2", "南岸二發電廠", (r"南岸二",)),
    ("NANAN3", "南岸三發電廠", (r"南岸三",)),
    ("NANAN4", "南岸四發電廠", (r"南岸四",)),
    ("NANANDIE", "南岸跌水發電廠", (r"南岸跌水", r"明潭跌水")),
    ("CHENSHA", "南岸沉砂池發電廠", (r"沉砂池",)),
    ("ZHUOSHUI", "濁水發電廠", (r"濁水",)),
    ("LIUGUI", "六龜發電廠", (r"六龜",)),
    ("ZHUMEN", "竹門發電廠", (r"竹門",)),
    ("DONGXING", "東興發電廠", (r"^東興發電廠$", r"^東興$")),
    ("RENZE", "仁澤地熱廠", (r"仁澤",)),
    ("YANTIAN", "台南鹽田太陽能", (r"台南鹽田太陽能", r"台南鹽田電氣室", r"^南鹽")),
    ("YANTIANBESS", "台南鹽田儲能", (r"台南鹽田儲能", r"^台南鹽田$")),
    ("DAWAN", "南投大彎太陽能", (r"大彎",)),
    ("CHANGLIN", "彰林太陽能", (r"彰林",)),
    ("BAONING", "高雄保寧太陽能", (r"保寧",)),
    ("GAOXIONGPARK", "高雄停車棚太陽能", (r"停車棚", r"高雄停車場")),
    ("GUISHANPUMP", "龜山加壓站太陽能", (r"龜山加壓站",)),
    ("FENGSHAN", "鳳山水庫太陽能", (r"鳳山水庫",)),
    ("DANAN", "大湳淨水廠太陽能", (r"大湳",)),
    ("LONGTANW", "龍潭淨水廠太陽能", (r"龍潭淨水",)),
    ("DANSHUI", "淡水配水站太陽能", (r"淡水配水", r"淡水淨水")),
    ("PINGZHEN", "平鎮淨水廠太陽能", (r"平鎮",)),
    ("DONGXINGS", "東興淨水廠太陽能", (r"東興淨水",)),
    ("OFFSHORE1", "離岸一期風力", (r"離岸一期",)),
    ("LONGMEN", "龍門風力", (r"尖風風力", r"龍門W")),
    ("YIZHU", "義竹太陽能", (r"義竹",)),
    ("CHIAYI", "嘉義分所太陽能", (r"嘉義分所",)),
    ("GAOXUN", "高訓太陽能", (r"高訓",)),
    ("TAIXI", "台西風力", (r"台西",)),
    ("TAIPEI", "台北辦公室太陽能", (r"台北辦公室",)),
    ("XIANGSHAN", "香山風力", (r"香山",)),
    ("GUANYUAN", "觀園風力", (r"觀園",)),
    ("TAICHUNGPORT", "台中港風力", (r"台中港", r"中港W")),
    ("CHANGGONG", "彰工風力", (r"彰工",)),
    ("MAILIAO", "麥寮風力", (r"麥寮",)),
    ("SIHU", "四湖風力", (r"四湖",)),
    ("WANGGONG", "王功風力", (r"王功",)),
    ("MINXIONG", "民雄太陽能", (r"民雄",)),
    ("CENTRALSTORE", "中部儲運太陽能", (r"中部儲運",)),
    ("XINBOGONG", "新伯公太陽能", (r"新伯公", r"東勢新伯公")),
    ("LUBEI", "路北太陽能", (r"路北",)),
    ("ZHONGDA", "中大太陽能", (r"中大",)),
    ("BEICHU", "北部儲運太陽能", (r"北部儲運", r"^北儲")),
    ("LONGJING", "龍井太陽能", (r"龍井",)),
    ("LUZHU", "蘆竹風力", (r"蘆竹",)),
    ("LONGTANS", "龍潭太陽能", (r"龍潭太陽能", r"龍潭E/S", r"^龍潭S$")),
    ("ZHUGONG", "竹工太陽能", (r"竹工",)),
    ("QIGU", "七股太陽能", (r"七股",)),
    ("SANMIN", "三民太陽能", (r"高雄E/S", r"^三民S$")),
    ("YANCHAO", "燕巢太陽能", (r"燕巢",)),
    ("CHANGBIN", "彰濱太陽能", (r"^彰濱太陽能$", r"^彰濱S$")),
    ("CHANGBINBESS", "彰濱光儲", (r"彰濱光儲",)),
    ("YONGXING", "永興風力", (r"永興",)),
    ("LUYUAN", "路園儲能", (r"路園儲能",)),
    ("LONGTANBESS", "龍潭儲能", (r"龍潭儲能",)),
    ("DONGSHAN", "冬山儲能", (r"冬山儲能",)),
)

# 廠內風光或混廠登錄：依機組名稱改歸實體電廠
UNIT_PLANT_RULES: tuple[tuple[str, str, str], ...] = (
    (r"^大潭", "TATAN", "大潭發電廠"),
    (r"^太潭", "TATAN", "大潭發電廠"),
    (r"^北儲", "BEICHU", "北部儲運太陽能"),
    (r"^吉貝$", "JIBEI", "吉貝發電廠"),
    (r"^中火", "TAICHUNG", "台中發電廠"),
    (r"^台中GAS$", "TAICHUNG", "台中發電廠"),
    (r"^台中#", "TAICHUNG", "台中發電廠"),
    (r"^台中CC", "TAICHUNG", "台中發電廠"),
    (r"^台中GT", "TAICHUNG", "台中發電廠"),
    (r"^台中ST", "TAICHUNG", "台中發電廠"),
)


_SUFFIX = re.compile(r"[\(（].*?[\)）]")
_SPACE = re.compile(r"\s+")


def as_int(value) -> Optional[int]:
    if value in (None, "", "NULL", "None"):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def path_key(t1, t2, t3, t4) -> tuple[int, int, int, int]:
    return (as_int(t1) or 0, as_int(t2) or 0, as_int(t3) or 0, as_int(t4) or 0)


def lookup_path(t1, t2, t3, t4) -> Optional[tuple[Optional[str], Optional[str], Optional[str], bool]]:
    key = path_key(t1, t2, t3, t4)
    if key in PATHS:
        return PATHS[key]
    # 有第四層但對照只建到第三層
    fallback = (key[0], key[1], key[2], 0)
    return PATHS.get(fallback)


def is_own_registration(t3) -> bool:
    n = as_int(t3)
    return n in OWN_TYPE3 if n is not None else False


def clean_factory_name(name: str) -> str:
    text = _SPACE.sub("", (name or "").strip())
    return text


def resolve_plant(factory_id: int, factory_name: str) -> dict:
    raw = clean_factory_name(factory_name)
    stripped = _SUFFIX.sub("", raw)
    for code, management_name, patterns in PLANT_GROUPS:
        if any(re.search(p, raw) or re.search(p, stripped) for p in patterns):
            return {
                "management_code": code,
                "management_name": management_name,
                "grouped": True,
                "factory_id": factory_id,
                "factory_name": factory_name,
            }
    # 儲能用電／發電廠名併回同一案場
    base = re.sub(r"[_]?[用電發電]+$", "", stripped)
    base = re.sub(r"(用電|發電)$", "", base)
    label = base or stripped or f"案場{factory_id}"
    code = f"F{factory_id}"
    return {
        "management_code": code,
        "management_name": label[:64],
        "grouped": False,
        "factory_id": factory_id,
        "factory_name": factory_name,
    }


def merge_storage_plant(plant: dict, factory_name: str) -> dict:
    name = clean_factory_name(factory_name)
    m = re.match(r"(.+儲能)_?(用電|發電)$", name)
    if not m:
        return plant
    site = m.group(1)
    return {
        **plant,
        "management_name": site[:64],
        "grouped": True,
        "storage_site": site,
    }


def grouped_plant(code: str) -> Optional[dict]:
    for management_code, management_name, _patterns in PLANT_GROUPS:
        if management_code == code:
            return {"management_code": management_code, "management_name": management_name, "grouped": True}
    for management_code, management_name, _patterns in SITE_CANON:
        if management_code == code:
            return {"management_code": management_code, "management_name": management_name, "grouped": False}
    return None


def canonical_site(*hints: str) -> Optional[dict]:
    texts = [clean_factory_name(h) for h in hints if h]
    for code, management_name, patterns in SITE_CANON:
        if any(re.search(p, text) for text in texts for p in patterns):
            return {"management_code": code, "management_name": management_name, "grouped": False}
    return None


def resolve_unit_plant(plant: dict, unit_name: str, factory_name: str) -> dict:
    name = clean_factory_name(unit_name)
    for pattern, code, management_name in UNIT_PLANT_RULES:
        if re.search(pattern, name):
            return {
                **plant,
                "management_code": code,
                "management_name": management_name,
                "grouped": code in {p[0] for p in PLANT_GROUPS},
            }
    if plant.get("grouped") or plant.get("storage_site"):
        return plant
    found = canonical_site(factory_name, plant.get("management_name") or "", unit_name)
    if not found:
        return plant
    return {**plant, **found}


def grouped_codes() -> frozenset[str]:
    return frozenset(code for code, _name, _patterns in PLANT_GROUPS)


def resolve_hydro_manager(*hints: str) -> Optional[dict]:
    texts = [clean_factory_name(h) for h in hints if h]
    for code, management_name, patterns in HYDRO_MANAGERS:
        if any(re.search(p, text) for text in texts for p in patterns):
            return {"management_code": code, "management_name": management_name, "grouped": True}
    return None


def resolve_manager(plant: dict, fuel_code: Optional[str], unit_name: str, factory_name: str) -> dict:
    if fuel_code in DRE_FUELS:
        return {
            **plant,
            "management_code": "DRE",
            "management_name": "再生能源處",
            "grouped": True,
        }
    if fuel_code in BESS_FUELS:
        return {
            **plant,
            "management_code": "DPS",
            "management_name": "供電處",
            "grouped": True,
        }
    if fuel_code in HYDRO_FUELS:
        found = resolve_hydro_manager(unit_name, factory_name, plant.get("management_name") or "")
        if found:
            return {**plant, **found}
    return plant
