"""把 Apify actor 的输出适配成我们工具已有的结构。

原则：**只做字段映射，不改语义。**
    actor 返回的是抓取结果（字段多、命名不一致），
    工具返回的是固定契约（origin/destination/options/…）。
    适配层负责翻译，工具层负责契约。
"""

import clock

# 只收这些类型；notice / error 是元信息，不是数据
FLIGHT_TYPES = ("flight", "flights")
# Booking 的住宿类型很多：只认 hotel/apartment 会把青旅、民宿整批漏掉
HOTEL_TYPES = ("hotel", "apartment", "hotels", "stay", "hostel", "guesthouse",
               "guest_house", "resort", "villa", "bed_and_breakfast", "motel",
               "homestay", "inn", "lodge", "camping")


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None



# ── 城市映射 ────────────────────────────────────────────────
# 快照按 IATA 存航班、按英文城市存酒店，而工具收到的是中文城市名。
# 这一层负责翻译，避免"存了快照却查不到"。

IATA = {
    # 中国
    "北京": "PEK", "上海": "SHA", "广州": "CAN", "深圳": "SZX", "成都": "CTU",
    "杭州": "HGH", "苏州": "SZV", "武汉": "WUH", "西安": "XIY", "重庆": "CKG",
    "南京": "NKG", "天津": "TSN", "青岛": "TAO", "厦门": "XMN", "昆明": "KMG",
    "长沙": "CSX", "郑州": "CGO", "济南": "TNA", "哈尔滨": "HRB", "沈阳": "SHE",
    "大连": "DLC", "福州": "FOC", "合肥": "HFE", "南昌": "KHN", "贵阳": "KWE",
    "南宁": "NNG", "海口": "HAK", "三亚": "SYX", "太原": "TYN", "兰州": "LHW",
    "银川": "INC", "西宁": "XNN", "乌鲁木齐": "URC", "拉萨": "LXA",
    "呼和浩特": "HET", "石家庄": "SJW", "温州": "WNZ", "宁波": "NGB",
    "无锡": "WUX", "桂林": "KWL", "丽江": "LJG", "张家界": "DYG",
    # 中小城市（此前缺失导致"洛阳不是机场代码"）
    "洛阳": "LYA", "南阳": "NNY", "襄阳": "XFN", "宜昌": "YIH", "连云港": "LYG",
    "常州": "CZX", "扬州": "YTY", "徐州": "XUZ", "威海": "WEH", "烟台": "YNT",
    "珠海": "ZUH", "惠州": "HUZ", "汕头": "SWA", "湛江": "ZHA", "义乌": "YIW",
    "舟山": "HSN", "台州": "HYN", "泉州": "JJN", "武夷山": "WUS", "黄山": "TXN",
    "景德镇": "JDZ", "九江": "JIU", "赣州": "KOW", "绵阳": "MIG", "泸州": "LZO",
    "宜宾": "YBP", "遵义": "ZYI", "大理": "DLU", "西双版纳": "JHG", "腾冲": "TCZ",
    "喀什": "KHG", "敦煌": "DNH", "包头": "BAV", "鄂尔多斯": "DSN", "唐山": "TVS",
    "秦皇岛": "BPE", "邯郸": "HDG", "长治": "CIH", "运城": "YCU", "临沂": "LYI",
    # 港澳台
    "香港": "HKG", "澳门": "MFM", "台北": "TPE", "高雄": "KHH",
    # 亚洲
    "东京": "NRT", "大阪": "KIX", "札幌": "CTS", "名古屋": "NGO",
    "福冈": "FUK", "冲绳": "OKA", "京都": "KIX",
    "首尔": "ICN", "釜山": "PUS", "济州": "CJU",
    "新加坡": "SIN", "曼谷": "BKK", "普吉": "HKT", "吉隆坡": "KUL",
    "雅加达": "CGK", "马尼拉": "MNL", "河内": "HAN", "胡志明": "SGN",
    "金边": "PNH", "仰光": "RGN", "加德满都": "KTM", "科伦坡": "CMB",
    "德里": "DEL", "孟买": "BOM", "迪拜": "DXB", "多哈": "DOH",
    "特拉维夫": "TLV", "伊斯坦布尔": "IST",
    # 欧洲
    "伦敦": "LHR", "巴黎": "CDG", "法兰克福": "FRA", "慕尼黑": "MUC",
    "柏林": "BER", "阿姆斯特丹": "AMS", "布鲁塞尔": "BRU", "苏黎世": "ZRH",
    "维也纳": "VIE", "罗马": "FCO", "米兰": "MXP", "马德里": "MAD",
    "巴塞罗那": "BCN", "里斯本": "LIS", "雅典": "ATH", "哥本哈根": "CPH",
    "斯德哥尔摩": "ARN", "奥斯陆": "OSL", "赫尔辛基": "HEL", "莫斯科": "SVO",
    "圣彼得堡": "LED", "华沙": "WAW", "布拉格": "PRG", "布达佩斯": "BUD",
    "都柏林": "DUB", "爱丁堡": "EDI", "雷克雅未克": "KEF",
    # 北美
    "纽约": "JFK", "洛杉矶": "LAX", "旧金山": "SFO", "西雅图": "SEA",
    "芝加哥": "ORD", "波士顿": "BOS", "华盛顿": "IAD", "拉斯维加斯": "LAS",
    "迈阿密": "MIA", "达拉斯": "DFW", "休斯顿": "IAH", "温哥华": "YVR",
    "多伦多": "YYZ", "蒙特利尔": "YUL",
    # 大洋洲 / 非洲 / 南美
    "悉尼": "SYD", "墨尔本": "MEL", "布里斯班": "BNE", "奥克兰": "AKL",
    "开罗": "CAI", "约翰内斯堡": "JNB", "内罗毕": "NBO", "卡萨布兰卡": "CMN",
    "圣保罗": "GRU", "里约": "GIG", "布宜诺斯艾利斯": "EZE", "圣地亚哥": "SCL",
}

CITY_EN = {
    "北京": "beijing", "上海": "shanghai", "广州": "guangzhou", "深圳": "shenzhen",
    "成都": "chengdu", "杭州": "hangzhou", "苏州": "suzhou", "武汉": "wuhan",
    "西安": "xian", "东京": "tokyo", "大阪": "osaka", "札幌": "sapporo",
    "京都": "kyoto", "首尔": "seoul", "新加坡": "singapore", "曼谷": "bangkok",
    "纽约": "new-york", "巴黎": "paris", "伦敦": "london",
    "法兰克福": "frankfurt", "慕尼黑": "munich",
}


def airport(city):
    """城市名 → IATA。**找不到就返回 None**，不要拿中文当机场代码传给上游。

    "洛阳" 曾被原样传给 Apify，actor 回 `invalid-airport-code`、返回 0 条，
    我们却把这次运行记为成功——于是每次查询都重采一遍，用户永远在等。
    """
    text = str(city or "").strip()
    if not text:
        return None
    upper = text.upper()
    if upper in IATA.values():
        return upper
    return IATA.get(text)          # 未知城市 → None


def notices(items):
    """从数据集里取出 notice/error，这些是"为什么没数据"的唯一线索。"""
    out = []
    for it in items or []:
        if it.get("type") not in ("notice", "error"):
            continue
        out.append({"kind": it.get("kind") or it.get("type"),
                    "error": (it.get("error") or it.get("notice") or "")[:200]})
    return out


def city_key(city):
    """酒店快照的键：优先英文名，其次原样小写。"""
    text = str(city or "").strip()
    return CITY_EN.get(text) or text.lower().replace(" ", "-")


# ── 航班 ────────────────────────────────────────────────────

def extract(items):
    """从数据集里挑出航班，转成 options 结构。"""
    out = []
    for it in items or []:
        if it.get("type") not in FLIGHT_TYPES:
            continue
        price = _num(it.get("price"))    # 国内航线经常抓不到价，不能因此丢掉航班
        legs = []
        for leg in it.get("legs") or []:
            legs.append({
                "from": leg.get("departAirport") or it.get("departAirport"),
                "to": leg.get("arriveAirport") or it.get("arriveAirport"),
                "flight": (leg.get("flightNumber")
                           or ",".join(it.get("flightNumbers") or [])),
                "minutes": leg.get("durationMinutes") or it.get("totalDurationMinutes"),
                "depart": leg.get("departAt"), "arrive": leg.get("arriveAt"),
                "airline": leg.get("airlineName") or it.get("airline"),
            })
        out.append({
            "type": "直飞" if not it.get("stops") else "转机(%d 次)" % it.get("stops"),
            "legs": legs or [{
                "from": it.get("departAirport"), "to": it.get("arriveAirport"),
                "flight": ",".join(it.get("flightNumbers") or []),
                "minutes": it.get("totalDurationMinutes"),
                "depart": it.get("departAt"), "arrive": it.get("arriveAt"),
                "airline": it.get("airline"),
            }],
            "total_minutes": it.get("totalDurationMinutes"),
            "total_price": round(price) if price is not None else None,
            "price_known": price is not None,
            "currency": it.get("currency") or "CNY",
            "airline": it.get("airline"),
            "is_best": bool(it.get("isBestFlight")),
        })
    out.sort(key=lambda o: (o["total_price"] is None, o["total_price"] or 0))
    return out


def to_result(origin, destination, options, fetched_at=None):
    """包成工具返回结构。"""
    return {
        "origin": origin, "destination": destination,
        "direct_available": any(o["type"].startswith("直飞") for o in options),
        "options": options[:6],
        "snapshot_at": fetched_at or clock.iso(),
        "note": ("来自航班采集快照（Google Flights），价格随时变动，以实际下单为准；"
                 "标记 price_known=false 的航班暂无公开报价"),
    }


# ── 酒店 ────────────────────────────────────────────────────

def extract_hotels(items):
    out = []
    for it in items or []:
        if it.get("type") not in HOTEL_TYPES:
            continue
        price = _num(it.get("price"))
        out.append({
            "name": it.get("name"),
            "price": round(price) if price is not None else None,
            "price_known": price is not None,
            "currency": it.get("currency") or "CNY",
            "rating": it.get("rating"),
            "stars": it.get("stars"),
            "address": ((it.get("address") or {}).get("full")
                        if isinstance(it.get("address"), dict) else it.get("address")),
            "breakfast": it.get("breakfast"),
            "check_in": it.get("checkInDate"), "check_out": it.get("checkOutDate"),
            "url": it.get("url"),
        })
    out.sort(key=lambda h: (h["price"] is None, h["price"] or 0))
    return out


def hotels_result(city, hotels, check_in=None, check_out=None, fetched_at=None):
    return {
        "city": city, "currency": hotels[0]["currency"] if hotels else "CNY",
        "unit": "每晚(该日期区间合计)" if hotels else "每晚",
        "check_in": check_in, "check_out": check_out,
        "hotels": hotels[:8],
        "snapshot_at": fetched_at or clock.iso(),
        "note": "来自酒店采集快照（Booking），价格为抓取时点的报价",
    }