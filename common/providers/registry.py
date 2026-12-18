"""取数入口：多源链路 + 缓存 + 过期后台刷新。

汇率：  frankfurter → exchangerate-api → 缓存 → 模拟
天气：  open-meteo → QWeather      → 缓存 → 模拟
航班：  Apify 快照 → 模拟（过期则在后台重采）
酒店：  Apify 快照 → 模拟（同上）

`DATA_MODE`：mock / real / auto
    mock  只走模拟（评测强制）
    real  只走真实源，失败即报错
    auto  逐级降级（默认）
"""

import clock
import providers
import providers.backup_sources as backup
import providers.cache as cache_mod
import providers.mock_provider as mock
import providers.real_sources as real
import providers.refresh as refresh
from providers import ProviderError, envelope

TTL = {"fx": 86400, "weather": 10800, "flights": 86400, "hotels": 86400}
_CACHE = None


def _cache():
    global _CACHE
    if _CACHE is None:
        _CACHE = cache_mod.Cache()
    return _CACHE


def _first_success(chain):
    """按顺序尝试多个真实源，返回 (data, source_name, errors)。"""
    errors = []
    for name, fn in chain:
        try:
            return fn(), name, errors
        except Exception as e:
            errors.append("%s: %s" % (name, str(e)[:80]))
    raise ProviderError("；".join(errors) or "无可用真实源")


def _resolve(kind, key_parts, chain, mock_fn, ttl_key=None, on_stale=None):
    mode = providers.mode()
    ttl = TTL.get(ttl_key or kind, 3600)
    cache = _cache()

    if mode != "real":
        hit = cache.get(kind, key_parts)
        if hit and not hit["stale"]:
            return envelope(hit["payload"], "cache", asof=hit["fetched_at"],
                            stale=False, mock=False)
        if hit and hit["stale"] and on_stale:
            on_stale()                      # 新鲜度不够：先返回，后台刷新

    if mode != "mock":
        try:
            data, source, errors = _first_success(chain)
            cache.put(kind, key_parts, data, ttl)
            return envelope(data, source, asof=clock.iso(),
                            stale=False, mock=False,
                            **({"fallback_errors": errors} if errors else {}))
        except ProviderError as e:
            if mode == "real":
                raise
            stale = cache.get(kind, key_parts, allow_stale=True)
            if stale:
                return envelope(stale["payload"], "cache-stale",
                                asof=stale["fetched_at"], stale=True, mock=False,
                                reason=str(e)[:120])
            return envelope(mock_fn(), "mock", stale=True, mock=True,
                            reason="真实源不可用：%s" % str(e)[:120])

    return envelope(mock_fn(), "mock", stale=False, mock=True)


# ── 汇率 ────────────────────────────────────────────────────

def fx(amount, src, dst, date=None):
    src, dst = (src or "").upper(), (dst or "").upper()
    key_parts = (src, dst, date or "latest")

    def _real(fn_name):
        def _call():
            r = fn_name(src, dst, date)
            return {"from": src, "to": dst, "rate": r["rate"],
                    "result": round(float(amount) * r["rate"], 2),
                    "rate_date": r["date"]}
        return _call

    chain = [("frankfurter", _real(real.fx_rate))]
    if not date:                       # 备用源只提供最新价，历史日期不再兜底
        chain.append(("exchangerate-api", _real(backup.fx_rate_exchangerate)))

    def _refresh():
        data, source, _ = _first_success(chain)
        _cache().put("fx", key_parts, data, TTL["fx"])
        return source

    out = _resolve("fx", key_parts, chain, lambda: mock.fx(amount, src, dst),
                   "fx", on_stale=lambda: refresh.spawn("fx:%s%s" % (src, dst), _refresh))
    if out.get("mock") or out.get("stale"):
        rate = out.get("rate")
        if rate:
            out["result"] = round(float(amount) * float(rate), 2)
    out.setdefault("amount", float(amount))
    return out


# ── 天气 ────────────────────────────────────────────────────

def weather(city, date=None, days=None):
    """天气永远不给"看起来对但其实不是那天"的数据。

    真实源失败（日期超范围、城市查不到、网络故障）时一律返回 error，
    由调用方告诉用户"查不到"，而不是拿模拟数据冒充实况。
    """
    day = None
    if date not in (None, "", "今天", "今日"):
        try:
            day = real._resolve_date(date, clock.today())
        except ProviderError as e:
            return envelope({"city": city, "date": str(date), "error": str(e)[:160]},
                            "error", mock=False, stale=False,
                            reason="无法解析日期：%s" % str(e)[:120])

    key_parts = (city, day or clock.today(), int(days or 1))
    mode = providers.mode()
    cache = _cache()

    if mode == "mock":
        return envelope(mock.weather(city, day), "mock", mock=True)

    if mode == "auto":
        hit = cache.get("weather", key_parts)
        if hit and not hit["stale"]:
            return envelope(hit["payload"], "cache", asof=hit["fetched_at"],
                            stale=False, mock=False)

    want_days = max(1, min(int(days or 1), 7))
    chain = [("open-meteo", lambda: real.weather_range(city, day, want_days)
              if want_days > 1 else real.weather_daily(city, day)),
             ("qweather", lambda: backup.qweather_daily(city, day))]
    try:
        data, source, errors = _first_success(chain)
    except ProviderError as e:
        if mode == "real":
            raise
        stale = cache.get("weather", key_parts, allow_stale=True)
        if stale:
            return envelope(stale["payload"], "cache-stale",
                            asof=stale["fetched_at"], stale=True, mock=False,
                            reason=str(e)[:120])
        return envelope({"city": city, "date": day, "error": str(e)[:160]},
                        "error", mock=False, stale=False,
                        reason="无法获取 %s 的天气：%s" % (day or "今天", str(e)[:120]))

    cache.put("weather", key_parts, data, TTL["weather"])
    return envelope(data, source, asof=clock.iso(), stale=False, mock=False,
                    **({"fallback_errors": errors} if errors else {}))


# ── 航班 / 酒店：快照 → 未收录则自动采集 ────────────────────

def _collect_args_flights(origin, destination, date=None, return_date=None, adults=None):
    import providers.adapters as adapters
    args = ["--origin", adapters.airport(origin),
            "--dest", adapters.airport(destination),
            "--date", date or clock.now_str("%Y-%m-%d"), "--skip-hotels"]
    if return_date:
        args += ["--return-date", return_date]
    if adults:
        args += ["--adults", str(adults)]
    return args


def _collect_args_hotels(city, check_in=None, check_out=None, rooms=None):
    # 用 --hotel-only：actor 要求 maxFlights>=1，跳过航班只能靠 origin/destination 留空
    return ["--hotel-city", city, "--hotel-only",
            "--checkin", check_in or clock.now_str("%Y-%m-%d"),
            "--checkout", check_out or clock.shift(days=3).strftime("%Y-%m-%d"),
            "--rooms", str(rooms or 1), "--max-hotels", "5"]


def _collect_result(key):
    """读最近一次采集结果（collect.py 写入 collect_log）。"""
    try:
        import providers.assets as assets
        st = assets.store()
        if not st:
            return None
        return st.db["collect_log"].find_one({"id": key}, {"_id": 0})
    except Exception:
        return None


def _pending(kind, key, reason, extra=None):
    """未收录时的返回：说清"在采集/为什么失败/大约多久"。"""
    data = extra or {}
    data.update({"status": "collecting", "kind": kind, "key": key})
    last = _collect_result(key)
    if last and not last.get("flights") and not last.get("hotels"):
        notices = last.get("notices") or []
        detail = notices[0]["error"] if notices else "上游没有返回任何结果"
        data["status"] = "failed"
        data["last_error"] = detail
        data["last_attempt"] = last.get("at")
        reason = ("采集已完成但**没有数据**：%s。"
                  "这通常是城市名无法转成机场代码，或该航线确实没有结果" % detail)
    fail = refresh.last_failure(key)
    if fail:
        data["status"] = "failed"
        data["retry_after_seconds"] = fail[0]
        data["last_error"] = fail[1]
        reason = "%s；上次采集失败：%s（%d 秒后可重试）" % (reason, fail[1], fail[0])
    return envelope(data, "pending", mock=False, stale=False,
                    collecting=True, reason=reason)


def flights(origin, destination, date=None, return_date=None, adults=None):
    import providers.adapters as adapters
    import providers.snapshot as snapshot

    ret = None
    if return_date not in (None, "", "无"):
        try:
            ret = real._resolve_date(return_date, clock.today())
        except ProviderError:
            ret = None

    code_a = adapters.airport(origin)
    code_b = adapters.airport(destination)
    if not code_a or not code_b:
        bad = origin if not code_a else destination
        return envelope({"origin": origin, "destination": destination,
                         "options": [], "error": "无法识别机场：%s" % bad},
                        "error", mock=False, stale=False,
                        reason=("%s 不在机场代码表里，无法查航班。"
                                "可改用附近的省会/枢纽城市，或告诉我对应的三字码" % bad))
    route = "%s-%s" % (code_a, code_b)
    day = None
    if date not in (None, "", "今天", "今日"):
        try:
            day = real._resolve_date(date, clock.today())
        except ProviderError as e:
            return envelope({"origin": origin, "destination": destination,
                             "options": [], "error": str(e)[:160]},
                            "error", mock=False, reason=str(e)[:120])

    # 先找"同日期"的快照；没有同日期时，用同航线的快照但要标明日期不符，
    # 同时后台按目标日期采集，下次就是准的。
    key = "%s-%s" % (route, day) if day else route
    snap = snapshot.load("flights", key)
    same_day = bool(snap and snap.get("payload"))

    if not same_day and day:
        started = refresh.spawn_collect("collect:%s" % key,
                                        _collect_args_flights(origin, destination, day, ret, adults))
        alt = snapshot.load("flights", route)
        if alt and alt.get("payload"):
            data = adapters.to_result(origin, destination, alt["payload"],
                                      fetched_at=alt.get("fetched_at"))
            snap_day = (alt.get("meta") or {}).get("query", {}).get("departureDate")
            data.update({"requested_date": day, "snapshot_date": snap_day,
                         "date_match": False,
                         "date_note": "快照是 %s 的班次，与你问的 %s 不是同一天；"
                                      "只有班次结构可参考" % (snap_day, day)})
            return envelope(data, "apify-snapshot", asof=alt.get("fetched_at"),
                            stale=True, mock=False, collecting=True,
                            reason="已开始采集 %s 的班次%s" % (
                                day, "" if started else "（未启动：刷新关闭或冷却中）"))
        return _pending(
            "flights", key,
            "尚未采集 %s %s 的航班%s，已开始后台采集（约 1~2 分钟）" % (
                route, day, "" if started else "（未启动：刷新关闭或冷却中）"),
            {"origin": origin, "destination": destination, "requested_date": day,
             "options": [], "direct_available": False})

    if not snap or not snap.get("payload"):
        started = refresh.spawn_collect("collect:%s" % key,
                                        _collect_args_flights(origin, destination, day, ret, adults))
        return _pending(
            "flights", key,
            "尚未采集 %s%s 的航班%s，已开始后台采集（约 1~2 分钟），稍后再问即可" % (
                route, (" %s" % day) if day else "",
                "" if started else "（未启动：刷新关闭或刚失败冷却中）"),
            {"origin": origin, "destination": destination, "requested_date": day,
             "options": [], "direct_available": False})

    if snap.get("stale"):
        refresh.spawn_collect("collect:%s" % key,
                              _collect_args_flights(origin, destination, day, ret, adults))

    data = adapters.to_result(origin, destination, snap["payload"],
                              fetched_at=snap.get("fetched_at"))
    snap_day = (snap.get("meta") or {}).get("query", {}).get("departureDate")
    data["requested_date"] = day
    data["snapshot_date"] = snap_day
    data["date_match"] = bool(day and snap_day and day == snap_day) or (not day)
    if day and snap_day and day != snap_day:
        data["date_note"] = ("快照是 %s 的班次，与你问的 %s 不是同一天，"
                             "只有班次结构可参考，票价与时刻需以实际查询为准" % (snap_day, day))
    return envelope(data, "apify-snapshot", asof=snap.get("fetched_at"),
                    stale=snap.get("stale", False), mock=False,
                    age_hours=snap.get("age_hours"))


def hotels(city, room_type=None, check_in=None, check_out=None, rooms=None):
    import providers.adapters as adapters
    import providers.snapshot as snapshot

    ci = co = None
    for label, value in (("check_in", check_in), ("check_out", check_out)):
        if value in (None, ""):
            continue
        try:
            resolved = real._resolve_date(value, clock.today())
        except ProviderError as e:
            return envelope({"city": city, "hotels": [], "error": str(e)[:160]},
                            "error", reason="无法解析%s：%s" % (label, str(e)[:100]))
        if label == "check_in":
            ci = resolved
        else:
            co = resolved
    if ci and not co:
        co = clock.shift(days=3).strftime("%Y-%m-%d")

    key = adapters.city_key(city)
    # 快照 key 带入住区间，同一城市不同日期不会互相覆盖
    snap_key = "%s_%s_%s" % (key, ci or "any", co or "any")
    snap = snapshot.load("hotels", snap_key) or snapshot.load("hotels", key)

    if not snap or not snap.get("payload"):
        started = refresh.spawn_collect(
            "collect:hotel:%s" % key,
            _collect_args_hotels(city, ci, co, rooms))
        return _pending(
            "hotels", key,
            "尚未采集 %s 的酒店数据%s，已开始后台采集（约 1~2 分钟），稍后再问即可" % (
                city, "" if started else "（未启动：刷新关闭或刚失败冷却中）"),
            {"city": city, "hotels": [], "currency": "CNY"})

    if snap.get("stale"):
        refresh.spawn_collect("collect:hotel:%s" % key,
                              _collect_args_hotels(city, ci, co, rooms))

    meta = snap.get("meta") or {}
    query = meta.get("query") or {}
    data = adapters.hotels_result(city, snap["payload"],
                                  check_in=query.get("checkIn"),
                                  check_out=query.get("checkOut"),
                                  fetched_at=snap.get("fetched_at"))
    return envelope(data, "apify-snapshot", asof=snap.get("fetched_at"),
                    stale=snap.get("stale", False), mock=False,
                    age_hours=snap.get("age_hours"))


def status():
    import providers.assets as assets
    info = providers.describe()
    cache = _cache()
    info.update({"cache": "mongo" if cache.store else "local",
                 "assets": assets.status(),
                 "refresh_enabled": refresh.enabled(),
                 "inflight": list(refresh.inflight()),
                 "ttl": dict(TTL)})
    return info