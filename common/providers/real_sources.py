"""真实数据源：汇率（frankfurter）与天气（open-meteo）。

两者都**不需要 API Key**，适合作为第一批真实接入。

注意两个数据特性：
    1. frankfurter 用 ECB 参考汇率，**每个工作日 16:00 CET 更新，周末不更新**。
       周六查到的是周五的数据——这不是 bug，是数据源的固有节奏，必须靠 `asof` 说明。
    2. open-meteo 返回的是**预报**，不是实测；按天聚合，时区需显式指定。
"""

import json
import urllib.error
import urllib.parse
import urllib.request

import clock
from mock_data import CITIES
from providers import ProviderError, envelope

UA = {"User-Agent": "agent-learning/1.0 (+study project)"}
TIMEOUT = 15


def _get_json(url, timeout=TIMEOUT):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ProviderError("HTTP %s: %s" % (e.code, e.reason))
    except urllib.error.URLError as e:
        raise ProviderError("网络不可达：%s" % e.reason)
    except ValueError as e:
        raise ProviderError("响应不是合法 JSON：%s" % e)


# ── 汇率 ────────────────────────────────────────────────────

FRANKFURTER = "https://api.frankfurter.app/latest?from=%s&to=%s"
FRANKFURTER_ON = "https://api.frankfurter.app/%s?from=%s&to=%s"


def fx_rate(src, dst, date=None):
    """返回 {rate, date, source}。date 是 ECB 的报价日（可能不是今天）。

    传 date 可查历史汇率（ECB 只保留工作日，周末会返回最近工作日）。
    """
    src, dst = (src or "").upper(), (dst or "").upper()
    if src == dst:
        return {"rate": 1.0, "date": date or clock.today(), "base": src, "quote": dst}
    if date:
        day = _resolve_date(date, clock.today())
        data = _get_json(FRANKFURTER_ON % (day, src, dst))
    else:
        data = _get_json(FRANKFURTER % (src, dst))
    rates = data.get("rates") or {}
    if dst not in rates:
        raise ProviderError("frankfurter 不支持 %s→%s" % (src, dst))
    return {"rate": float(rates[dst]), "date": data.get("date") or clock.today(),
            "base": src, "quote": dst}


# ── 天气 ────────────────────────────────────────────────────

GEOCODE = ("https://geocoding-api.open-meteo.com/v1/search"
           "?name=%s&count=1&language=zh&format=json")
FORECAST = ("https://api.open-meteo.com/v1/forecast"
            "?latitude=%s&longitude=%s"
            "&daily=temperature_2m_max,temperature_2m_min,weathercode,precipitation_probability_max"
            "&timezone=Asia%%2FShanghai&forecast_days=7")

# WMO weather code → 中文
WMO = {0: "晴", 1: "晴间多云", 2: "多云", 3: "阴", 45: "雾", 48: "雾凇",
       51: "毛毛雨", 53: "小雨", 55: "中雨", 61: "小雨", 63: "中雨", 65: "大雨",
       71: "小雪", 73: "中雪", 75: "大雪", 80: "阵雨", 81: "强阵雨", 82: "暴雨",
       95: "雷阵雨", 96: "雷雨伴冰雹", 99: "强雷雨"}


def _coords(city):
    info = CITIES.get(city) or {}
    lat, lon = info.get("lat"), info.get("lon")
    if lat is None or lon is None:
        geo = _get_json(GEOCODE % urllib.parse.quote(city))
        results = geo.get("results") or []
        if not results:
            raise ProviderError("找不到城市坐标：%s" % city)
        lat, lon = results[0]["latitude"], results[0]["longitude"]
    return float(lat), float(lon)


def weather_range(city, date=None, days=1):
    """连续多天预报。返回 {"city", "days": [...], "note"}。"""
    first = weather_daily(city, date)
    days = max(1, min(int(days or 1), 7))
    if days == 1:
        return first
    start = _resolve_date(date or "今天", clock.today())
    out = [first]
    from datetime import date as _d, timedelta
    base = _d.fromisoformat(start)
    for i in range(1, days):
        day = (base + timedelta(days=i)).isoformat()
        try:
            out.append(weather_daily(city, day))
        except ProviderError:
            break
    return {"city": first["city"], "start": start, "days": out,
            "note": "open-meteo 预报，非实测"}


def weather_daily(city, date=None):
    """按天返回。date 接受 'YYYY-MM-DD' / '今天' / '明天' / None。"""
    lat, lon = _coords(city)
    data = _get_json(FORECAST % (lat, lon))
    daily = data.get("daily") or {}
    dates = daily.get("time") or []
    if not dates:
        raise ProviderError("open-meteo 返回空 forecast")

    target = _resolve_date(date, dates[0])
    if target not in dates:
        raise ProviderError("预报范围只到 %s，不包含 %s" % (dates[-1], target))
    i = dates.index(target)

    code = (daily.get("weathercode") or [])[i]
    return {
        "city": city, "date": target,
        "condition": WMO.get(code, "未知"),
        "temp_low": (daily.get("temperature_2m_min") or [])[i],
        "temp_high": (daily.get("temperature_2m_max") or [])[i],
        "precip_prob": (daily.get("precipitation_probability_max") or [None])[i],
        "note": "open-meteo 预报，非实测",
    }


def _resolve_date(text, today_str):
    """把各种写法统一成年月日。相对日期与缺年份都基于 clock（可被 EVAL_NOW 冻结）。

    支持：今天/明天/后天/大后天、YYYY-MM-DD、MM-DD、M月D日、M/D。
    缺年份时按"今年"补，若已过则顺延到明年（用户说"12-23"通常指未来那天）。
    """
    import re
    from datetime import date as _date, timedelta

    text = str(text or "").strip()
    if text in ("", "今天", "今日"):
        return today_str

    delta = {"明天": 1, "明日": 1, "后天": 2, "大后天": 3}.get(text)
    if delta is not None:
        return (clock.now().date() + timedelta(days=delta)).isoformat()

    try:
        return _date.fromisoformat(text).isoformat()
    except ValueError:
        pass

    m = re.match(r"^(\d{1,2})[-/月](\d{1,2})日?$", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        today = clock.now().date()
        for year in (today.year, today.year + 1):
            try:
                cand = _date(year, month, day)
            except ValueError:
                raise ProviderError("日期不存在：%s" % text)
            if cand >= today:
                return cand.isoformat()
        return _date(today.year + 1, month, day).isoformat()

    raise ProviderError("看不懂的日期：%s（支持 12-23 / 12月23日 / 2026-12-23 / 明天）" % text)
