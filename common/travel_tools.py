"""差旅场景工具：天气、汇率、航班、酒店、网页搜索。

数据来自 `providers/` 抽象层，默认走真实源（open-meteo / frankfurter / Apify 快照），
真实源不可用时按 TTL 降级到缓存或模拟数据。每条返回都带
`source` / `asof` / `stale` / `mock`，回答时应据实说明来源与新鲜度。

每个工具需要的参数**按各自的业务需要设定**，不搞统一模板：
    天气  → 城市 + 日期/天数（预报有范围限制）
    汇率  → 金额 + 币种对 + 可选历史日期
    航班  → 起降城市 + 出发日期 + 可选返程日期/人数
    酒店  → 城市 + 入住/退房日期 + 可选房型/间数
"""

import providers.registry as data_source
from mock_data import CITIES, WEB_SNIPPETS

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _city(name):
    """把用户写的城市名收敛到内置城市；找不到返回 None（不代表非法）。"""
    text = str(name or "").strip()
    if text in CITIES:
        return text
    for city in CITIES:
        if city in text or text in city:
            return city
    return None


def _text(value):
    return str(value or "").strip()


# ── 天气 ────────────────────────────────────────────────────

def get_weather(args):
    city = _text(args.get("city")) or _city(args.get("city"))
    if not city:
        return {"error": "请提供城市名"}
    date = _text(args.get("date")) or None
    days = args.get("days")
    try:
        days = int(days) if days not in (None, "") else None
    except (TypeError, ValueError):
        days = None
    try:
        return data_source.weather(city, date, days)
    except Exception as e:
        return {"error": "取数失败：%s" % e}


# ── 网页搜索（离线）─────────────────────────────────────────

def web_search(args):
    query = _text(args.get("query"))
    if not query:
        return {"error": "query 为空"}
    k = max(1, min(int(args.get("k") or 2), 3))
    hits = [{"snippet": text, "url": url}
            for keys, text, url in WEB_SNIPPETS if any(w in query for w in keys)]
    if not hits:
        hits = [{"snippet": "离线语料未收录该主题。可尝试：汇率、签证、天气、时差、插座。",
                 "url": "mock://no-result"}]
    return {"query": query, "mock": True, "count": len(hits), "results": hits[:k],
            "note": "这是离线语料检索结果，不是实时联网内容；回答时不要声称已联网检索。"}


# ── 航班 ────────────────────────────────────────────────────

def find_flights(args):
    # 先尝试收敛到内置城市；收敛不到就用原名——真实源按 IATA 查，
    # 不受内置城市表限制（"洛阳→昆明"这类必须能查）
    origin = _city(args.get("origin")) or _text(args.get("origin"))
    dest = _city(args.get("destination")) or _text(args.get("destination"))
    if not origin or not dest:
        return {"error": "请提供出发城市与目的城市"}
    if origin == dest:
        return {"error": "起点与终点相同"}

    date = _text(args.get("date")) or None
    return_date = _text(args.get("return_date")) or None
    adults = args.get("adults")
    try:
        adults = int(adults) if adults not in (None, "") else None
    except (TypeError, ValueError):
        adults = None

    try:
        out = data_source.flights(origin, dest, date, return_date, adults)
    except Exception as e:
        return {"error": "取数失败：%s" % e}
    if isinstance(out, dict) and not date and out.get("options"):
        out["hint"] = "未指定出发日期：返回的是该航线快照班次；如需某天的班次请带上日期再问"
    return out


# ── 酒店 ────────────────────────────────────────────────────

def get_hotel_prices(args):
    city = _city(args.get("city")) or _text(args.get("city"))
    if not city:
        return {"error": "请提供城市名"}

    check_in = _text(args.get("check_in")) or None
    check_out = _text(args.get("check_out")) or None
    room_type = _text(args.get("room_type")) or None
    rooms = args.get("rooms")
    try:
        rooms = int(rooms) if rooms not in (None, "") else None
    except (TypeError, ValueError):
        rooms = None

    try:
        return data_source.hotels(city, room_type, check_in, check_out, rooms)
    except Exception as e:
        return {"error": "取数失败：%s" % e}


# ── 工具声明 ────────────────────────────────────────────────

FUNCS = {
    "get_weather": get_weather,
    "web_search": web_search,
    "find_flights": find_flights,
    "get_hotel_prices": get_hotel_prices,
}

DATE_HINT = "支持 2026-12-23 / 12-23 / 12月23日 / 明天 / 后天"

TOOLS = [
    {
        "type": "function",
        "name": "get_weather",
        "description": (
            "查询城市天气预报（真实数据：open-meteo，失败时用 QWeather，再失败用缓存）。\n"
            "返回天气状况、最低/最高温、降水概率；可一次返回连续多天。\n"
            "什么时候用：问某地天气、要不要带伞、穿什么、多天行程的天气。\n"
            "注意：预报有范围限制（约 7 天），超出范围会明确告知查不到，不会编造。\n"
            "全球城市可用；回答时应说明来源与预报性质（预报≠实测）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 成都、东京、昆明"},
                "date": {"type": "string",
                         "description": "起始日期，" + DATE_HINT + "；默认今天"},
                "days": {"type": "integer",
                         "description": "连续天数 1~7。多天出差/旅行一次查完，不要一天一天问"},
            },
            "required": ["city"],
        },
    },
    {
        "type": "function",
        "name": "web_search",
        "description": (
            "离线语料检索（不联网）。返回摘要与来源 URL，覆盖签证、时差、插座、汇率常识等。\n"
            "什么时候用：需要通用旅行常识，而这些常识不在差旅库里。\n"
            "什么时候别用：查天气用 get_weather、航班用 find_flights、酒店用 get_hotel_prices、"
            "汇率用 convert_currency；本地文档用 search_docs。\n"
            "回答时应说明这是离线语料，不是实时联网。"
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
            "查询航班（真实数据：Apify 采集的 Google Flights 快照，按城市对+日期缓存）。\n"
            "返回直飞与转机方案，含航班号、航司、起降时间、时长、价格。\n"
            "什么时候用：问怎么去、有没有直飞、某天机票多少钱、返程怎么走。\n"
            "重要：\n"
            "  · 用户说了日期就必须传 date；否则返回的是该航线「任意日期」的快照班次\n"
            "  · 往返一次问清就传 return_date，不用分两次查\n"
            "  · 首次查询某城市对会触发后台采集（约 1~2 分钟），期间返回 status=collecting\n"
            "  · 价格可能缺失（price_known=false），这时只有班次信息，没有票价\n"
            "  · 城市用中文名即可，内部会转机场三字码；查不到会明确说「无法识别机场」"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "origin": {"type": "string", "description": "出发城市，如 洛阳、北京"},
                "destination": {"type": "string", "description": "到达城市，如 昆明、东京"},
                "date": {"type": "string", "description": "出发日期，" + DATE_HINT},
                "return_date": {"type": "string",
                                "description": "可选：返程日期，用于一次查完整往返"},
                "adults": {"type": "integer", "description": "可选：成人人数，默认 1"},
            },
            "required": ["origin", "destination"],
        },
    },
    {
        "type": "function",
        "name": "get_hotel_prices",
        "description": (
            "查询酒店价格（真实数据：Apify 采集的 Booking 快照，按城市+入住区间缓存）。\n"
            "返回具体酒店名称、价格、评分、地址。\n"
            "什么时候用：问住哪儿、住宿预算、某几晚多少钱。\n"
            "重要：\n"
            "  · **用户说了入住/退房日期就要传 check_in / check_out**，价格随日期变化很大\n"
            "  · 首次查询某城市会触发后台采集（约 1~2 分钟），期间返回 status=collecting\n"
            "  · 真实源返回的是**具体酒店**（含青旅、民宿），不是按房型的理论价；\n"
            "    room_type 只在模拟数据里有意义\n"
            "  · 价格可能是该区间合计而非每晚，注意返回里的 unit 字段"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名，如 成都、东京"},
                "check_in": {"type": "string", "description": "入住日期，" + DATE_HINT},
                "check_out": {"type": "string", "description": "退房日期，" + DATE_HINT},
                "rooms": {"type": "integer", "description": "可选：房间数，默认 1"},
                "room_type": {"type": "string",
                              "description": "可选：仅模拟数据使用（标准间/大床房/家庭房/套房）"},
            },
            "required": ["city"],
        },
    },
]