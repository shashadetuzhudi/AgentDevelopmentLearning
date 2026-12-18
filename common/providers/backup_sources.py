"""备用数据源：exchangerate-api（汇率）、QWeather（天气）。

两者都需要 key，都在 `config.local.ini`：
    [fx]      api_key = ...
    [weather] qweather_key = ... / qweather_host = ...

QWeather 的坑（实测）：
    key 绑定**账号专属 API Host**，用 `devapi.qweather.com` 会返回
    403 invalid-host。host 需要从控制台复制，填 `qweather_host`。
    未配置时该备用源直接跳过，不影响主链路。
"""

import configparser
import gzip
import json
import os
import urllib.error
import urllib.parse
import urllib.request

import clock
from config import ROOT
from providers import ProviderError

UA = {"User-Agent": "agent-learning/1.0", "Accept-Encoding": "gzip"}
LOCAL = os.path.join(ROOT, "config.local.ini")


def _local(section, key, default=""):
    if not os.path.exists(LOCAL):
        return default
    cfg = configparser.ConfigParser()
    cfg.read(LOCAL, encoding="utf-8")
    return (cfg.get(section, key, fallback=default) or default).strip()


def _get(url, timeout=15):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
        raise ProviderError("HTTP %s: %s" % (e.code, raw.decode("utf-8", "replace")[:160]))
    except urllib.error.URLError as e:
        raise ProviderError("网络不可达：%s" % e.reason)
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as e:
        raise ProviderError("响应不是 JSON：%s" % e)


# ── 汇率：exchangerate-api ─────────────────────────────────

def fx_key():
    return os.environ.get("FX_API_KEY") or _local("fx", "api_key")


def fx_rate_exchangerate(src, dst):
    key = fx_key()
    if not key:
        raise ProviderError("未配置 exchangerate-api key")
    url = "https://v6.exchangerate-api.com/v6/%s/pair/%s/%s" % (key, src, dst)
    try:
        data = _get(url)
    except ProviderError as e:
        # 该端点的 TLS 在部分网络下会被拦；显式开关才允许退到明文
        if "SSL" not in str(e) and "EOF" not in str(e):
            raise
        if os.environ.get("ALLOW_INSECURE_HTTP") != "1":
            raise ProviderError("TLS 被拦，且未开启 ALLOW_INSECURE_HTTP")
        data = _get(url.replace("https://", "http://"))
    if data.get("result") != "success":
        raise ProviderError("exchangerate-api 返回异常：%s" % str(data)[:120])
    rate = data.get("conversion_rate")
    if rate is None:
        raise ProviderError("exchangerate-api 无 conversion_rate")
    return {"rate": float(rate),
            "date": str(data.get("time_last_update_utc") or "")[:16] or clock.today(),
            "base": src, "quote": dst}


# ── 天气：QWeather ─────────────────────────────────────────

WMO_LIKE = {"晴": "晴", "多云": "多云", "阴": "阴", "小雨": "小雨", "中雨": "中雨",
            "大雨": "大雨", "小雪": "小雪", "中雪": "中雪", "大雪": "大雪",
            "雾": "雾", "霾": "霾", "雷阵雨": "雷阵雨"}


def qweather_cfg():
    return {"key": os.environ.get("QWEATHER_KEY") or _local("weather", "qweather_key"),
            "host": os.environ.get("QWEATHER_HOST") or _local("weather", "qweather_host")}


def qweather_daily(city, date=None):
    cfg = qweather_cfg()
    if not cfg["key"] or not cfg["host"]:
        raise ProviderError("未配置 QWeather（需要 key 与专属 host）")

    host = cfg["host"].strip().rstrip("/")
    geo = _get("https://%s/geo/v2/city/lookup?location=%s&key=%s"
               % (host, urllib.parse.quote(city), cfg["key"]))
    locations = geo.get("location") or []
    if not locations:
        raise ProviderError("QWeather 找不到城市：%s" % city)
    loc_id = locations[0]["id"]

    data = _get("https://%s/v7/weather/3d?location=%s&key=%s"
                % (host, loc_id, cfg["key"]))
    if data.get("code") != "200":
        raise ProviderError("QWeather 返回 code=%s" % data.get("code"))
    daily = data.get("daily") or []
    if not daily:
        raise ProviderError("QWeather 无预报数据")

    target = date or clock.today()
    hit = next((d for d in daily if d.get("fxDate") == target), None)
    if hit is None:
        # 关键：宁可报错，也不能把今天的天气当成目标日期的返回
        raise ProviderError("QWeather 预报不含 %s（仅覆盖 %s ~ %s）" % (
            target, daily[0].get("fxDate"), daily[-1].get("fxDate")))
    return {
        "city": city, "date": hit.get("fxDate"),
        "condition": WMO_LIKE.get(hit.get("textDay"), hit.get("textDay") or "未知"),
        "temp_low": _num(hit.get("tempMin")), "temp_high": _num(hit.get("tempMax")),
        "precip_prob": _num(hit.get("precip")),
        "note": "和风天气预报，非实测",
    }


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None