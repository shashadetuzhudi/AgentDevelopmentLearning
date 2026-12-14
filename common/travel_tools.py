"""出差/旅行场景的模拟工具：天气、网页搜索、航班、酒店。

全部基于 mock_data.py 的离线假数据，**不联网、不代表真实行情**。
每个工具都返回 dict，由上层序列化后交给模型。
"""

import hashlib
import re

from mock_data import (CITIES, CITY_BASE_PRICE, DIRECT_FLIGHTS, ROOM_TYPES,
                       WEEKDAY_FACTOR, WEATHER_BASE, WEB_SNIPPETS)

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# 航线表：双向展开，(起点, 终点) -> 航班信息
ROUTES = {}
for a, b, minutes, price, no in DIRECT_FLIGHTS:
    ROUTES[(a, b)] = {"minutes": minutes, "price": price, "flight": no}
    ROUTES[(b, a)] = {"minutes": minutes, "price": price, "flight": no}


def _city(name):
    """把用户写的城市名收敛到已知城市；找不到返回 None。"""
    text = str(name or "").strip()
    if text in CITIES:
        return text
    for city in CITIES:
        if city in text or text in city:
            return city
    return None


# ── 天气 ────────────────────────────────────────────────────

def get_weather(args):
    city = _city(args.get("city"))
    if not city:
        return {"error": "未知城市，可用：%s" % "、".join(CITIES)}
    day = str(args.get("date") or "今天").strip()
    low, high, options = WEATHER_BASE[city]
    seed = int(hashlib.md5((city + day).encode()).hexdigest()[:6], 16)
    return {
        "city": city, "date": day, "mock": True,
        "condition": options[seed % len(options)],
        "temp_low": low + seed % 3,
        "temp_high": high - seed % 3,
        "humidity_pct": 40 + seed % 45,
        "wind": "%d 级" % (1 + seed % 4),
    }


# ── 网页搜索（模拟）─────────────────────────────────────────

def web_search(args):
    query = str(args.get("query") or "").strip()
    if not query:
        return {"error": "query 为空"}
    k = max(1, min(int(args.get("k") or 2), 3))
    hits = [{"snippet": text, "url": url}
            for keys, text, url in WEB_SNIPPETS if any(w in query for w in keys)]
    if not hits:
        hits = [{"snippet": "模拟搜索引擎未收录该主题。可尝试：汇率、签证、天气、时差、插座。",
                 "url": "mock://no-result"}]
    return {"query": query, "mock": True, "count": len(hits), "results": hits[:k],
            "note": "这是离线模拟结果，不是真实网页内容；回答时不要声称已联网检索。"}


# ── 航班 ────────────────────────────────────────────────────

def _leg(a, b):
    info = ROUTES.get((a, b))
    if not info:
        return None
    return {"from": a, "to": b, "flight": info["flight"],
            "minutes": info["minutes"], "price": info["price"]}


def find_flights(args):
    origin = _city(args.get("origin"))
    dest = _city(args.get("destination"))
    if not origin or not dest:
        return {"error": "未知城市，可用：%s" % "、".join(CITIES)}
    if origin == dest:
        return {"error": "起点与终点相同"}

    direct = _leg(origin, dest)
    options = []
    if direct:
        options.append({"type": "直飞", "legs": [direct], "total_minutes": direct["minutes"],
                        "total_price": direct["price"]})

    # 转机：找一个中转城市，两段都有直飞
    for hub in CITIES:
        if hub in (origin, dest):
            continue
        first, second = _leg(origin, hub), _leg(hub, dest)
        if first and second:
            options.append({"type": "转机(%s)" % hub, "legs": [first, second],
                            "total_minutes": first["minutes"] + second["minutes"] + 90,
                            "total_price": first["price"] + second["price"]})

    if not options:
        return {"error": "暂无航线数据：%s → %s" % (origin, dest)}

    options.sort(key=lambda o: o["total_price"])
    return {
        "origin": origin, "destination": dest, "mock": True,
        "direct_available": bool(direct),
        "options": options[:4],
        "note": "模拟票价，中转时间为估算的 90 分钟衔接；实际需以航司为准。",
    }


# ── 酒店 ────────────────────────────────────────────────────

def get_hotel_prices(args):
    city = _city(args.get("city"))
    if not city:
        return {"error": "未知城市，可用：%s" % "、".join(CITIES)}
    base = CITY_BASE_PRICE[city]
    only = str(args.get("room_type") or "").strip()
    rooms = {only: ROOM_TYPES[only]} if only in ROOM_TYPES else ROOM_TYPES

    table = {}
    for room, factor in rooms.items():
        table[room] = {day: int(round(base * factor * WEEKDAY_FACTOR[day]))
                       for day in WEEKDAYS}
    return {
        "city": city, "mock": True, "currency": "CNY", "unit": "每晚",
        "prices": table,
        "cheapest_day": min(WEEKDAYS, key=lambda d: table[list(table)[0]][d]),
        "note": "模拟房价，含税前的标准报价；节假日与展会期间会更高。",
    }


# ── 工具声明 ────────────────────────────────────────────────

FUNCS = {
    "get_weather": get_weather,
    "web_search": web_search,
    "find_flights": find_flights,
    "get_hotel_prices": get_hotel_prices,
}

TOOLS = [
    {
        "type": "function",
        "name": "get_weather",
        "description": (
            "查询某城市的天气（模拟数据，离线）。返回天气状况、最低/最高温、湿度、风力。"
            "什么时候用：用户问某地天气、要不要带伞、穿什么。"
            "什么时候别用：问气候规律或旅行建议用 web_search；问时差用 web_search。"
            f"可用城市：{'、'.join(CITIES)}。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 东京"},
                "date": {"type": "string", "description": "日期，如 明天、12-15；默认今天"},
            },
            "required": ["city"],
        },
    },
    {
        "type": "function",
        "name": "web_search",
        "description": (
            "模拟网页搜索（离线，不联网）。返回若干条摘要与来源 URL。"
            "什么时候用：需要签证政策、时差、插座电压、汇率常识这类通用资料。"
            "什么时候别用：查本地项目文档用 search_docs；查天气用 get_weather；"
            "查航班用 find_flights。回答时应说明这些是模拟结果。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索词，自然语句即可"},
                "k": {"type": "integer", "description": "返回条数，默认 2，上限 3"},
            },
            "required": ["query"],
        },
    },
    {
        "type": "function",
        "name": "find_flights",
        "description": (
            "查询两城市之间的航班（模拟数据）。返回直飞与转机方案，含航班号、时长、单程价格。"
            "并非所有城市对都有直飞，此时只返回转机方案。"
            "什么时候用：用户问怎么去、有没有直飞、机票大概多少钱。"
            "什么时候别用：查酒店用 get_hotel_prices；查汇率用 convert_currency。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "origin": {"type": "string", "description": "出发城市，如 北京"},
                "destination": {"type": "string", "description": "到达城市，如 纽约"},
            },
            "required": ["origin", "destination"],
        },
    },
    {
        "type": "function",
        "name": "get_hotel_prices",
        "description": (
            "查询某城市酒店价格（模拟数据）。按房型给出周一到周日的每晚价格。"
            "什么时候用：用户问住哪儿贵不贵、周末是否涨价、预算多少。"
            "什么时候别用：查机票用 find_flights；算总价用 calculate。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 巴黎"},
                "room_type": {"type": "string", "description": "房型：标准间/大床房/家庭房/套房；不填则全部"},
            },
            "required": ["city"],
        },
    },
]