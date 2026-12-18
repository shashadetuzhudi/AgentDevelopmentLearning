"""模拟数据源：真实 API 不可用时的兜底，也是评测的确定性来源。

从 `travel_tools.py` / `tools.py` 搬过来的**纯计算**，不含工具声明与参数校验。
返回结构在原有字段上追加"来源三件套"：`source` / `asof` / `stale`，并保留 `mock: true`。
"""

import hashlib

from mock_data import (CITIES, CITY_BASE_PRICE, DIRECT_FLIGHTS, ROOM_TYPES,
                       WEEKDAY_FACTOR, WEATHER_BASE)

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# 双向航线表：与 travel_tools 里原来的 ROUTES 构造方式一致
ROUTES = {}
for _a, _b, _minutes, _price, _no in DIRECT_FLIGHTS:
    ROUTES[(_a, _b)] = {"minutes": _minutes, "price": _price, "flight": _no}
    ROUTES[(_b, _a)] = {"minutes": _minutes, "price": _price, "flight": _no}
from providers import envelope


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

def weather(city, date=None):
    city = _city(city)
    if not city:
        # 模拟库里只有少数城市；未知城市不是异常，而是"没有模拟数据"
        return envelope({"city": city, "date": date or "今天",
                         "error": "模拟数据不含该城市", "available": list(CITIES)},
                        "mock", mock=True)
    day = str(date or "今天").strip()
    low, high, options = WEATHER_BASE[city]
    seed = int(hashlib.md5((city + day).encode()).hexdigest()[:6], 16)
    return envelope({
        "city": city, "date": day,
        "condition": options[seed % len(options)],
        "temp_low": low + seed % 3,
        "temp_high": high - seed % 3,
        "humidity_pct": 40 + seed % 45,
        "wind": "%d 级" % (1 + seed % 4),
        "note": "模拟天气，非实时",
    }, "mock", mock=True)


# ── 汇率 ────────────────────────────────────────────────────

# 演示用固定汇率：1 单位外币 = 多少人民币
RATES = {"CNY": 1.0, "USD": 7.10, "EUR": 7.72, "JPY": 0.0468,
         "KRW": 0.0051, "HKD": 0.91, "GBP": 8.95, "SGD": 5.28, "THB": 0.198}


def fx(amount, src, dst, date=None):
    src, dst = (src or "").upper(), (dst or "").upper()
    if src not in RATES or dst not in RATES:
        raise KeyError("%s/%s" % (src, dst))
    value = float(amount) * RATES[src] / RATES[dst]
    return envelope({
        "from": src, "to": dst, "amount": float(amount),
        "rate": round(RATES[src] / RATES[dst], 6),
        "rate_date": date or "今天",
        "result": round(value, 2),
        "note": "演示用固定汇率，非实时行情",
    }, "mock", mock=True)


# ── 航班 ────────────────────────────────────────────────────

def _leg(a, b):
    info = ROUTES.get((a, b))
    if not info:
        return None
    return {"from": a, "to": b, "flight": info["flight"],
            "minutes": info["minutes"], "price": info["price"]}


def flights(origin, destination, date=None, return_date=None, adults=None):
    origin, dest = _city(origin), _city(destination)
    if not origin or not dest:
        raise KeyError("未知城市")
    if origin == dest:
        raise ValueError("起点与终点相同")

    direct = _leg(origin, dest)
    options = []
    if direct:
        options.append({"type": "直飞", "legs": [direct],
                        "total_minutes": direct["minutes"],
                        "total_price": direct["price"]})
    for hub in CITIES:
        if hub in (origin, dest):
            continue
        first, second = _leg(origin, hub), _leg(hub, dest)
        if first and second:
            options.append({"type": "转机(%s)" % hub, "legs": [first, second],
                            "total_minutes": first["minutes"] + second["minutes"] + 90,
                            "total_price": first["price"] + second["price"]})
    if not options:
        raise LookupError("暂无航线数据")

    options.sort(key=lambda o: o["total_price"])
    return envelope({
        "origin": origin, "destination": dest,
        "requested_date": date, "return_date": return_date,
        "direct_available": bool(direct),
        "options": options[:4],
        "note": "模拟票价，中转时间为估算的 90 分钟衔接；实际需以航司为准。",
    }, "mock", mock=True)


# ── 酒店 ────────────────────────────────────────────────────

def hotels(city, room_type=None, check_in=None, check_out=None, rooms=None):
    city = _city(city)
    if not city:
        raise KeyError("未知城市")
    base = CITY_BASE_PRICE[city]
    only = str(room_type or "").strip()
    rooms = {only: ROOM_TYPES[only]} if only in ROOM_TYPES else ROOM_TYPES

    table = {}
    for room, factor in rooms.items():
        table[room] = {day: int(round(base * factor * WEEKDAY_FACTOR[day]))
                       for day in WEEKDAYS}
    first_room = list(table)[0]
    return envelope({
        "city": city, "currency": "CNY", "unit": "每晚",
        "prices": table,
        "cheapest_day": min(WEEKDAYS, key=lambda d: table[first_room][d]),
        "check_in": check_in, "check_out": check_out, "rooms": rooms or 1,
        "note": "模拟房价，含税前的标准报价；节假日与展会期间会更高。",
    }, "mock", mock=True)