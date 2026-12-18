"""差旅查询工具：让模型直接查结构化数据，而不是翻会话。

为什么要有这两个工具：
    `recall` 查的是"聊过什么"（原文），适合回答"当时怎么说的"；
    `trip_query` 查的是"事实是什么"（结构化），适合回答"几次/多少钱/什么时候"。
    计数类、比较类问题必须走后者，否则永远数不准。
"""

import json

import travel_schema as S
import travel_store


def _fmt_trip(doc, brief=True):
    budget = doc.get("budget") or {}
    data = {
        "trip_id": doc.get("id"),
        "title": doc.get("title"),
        "city": (doc.get("destination") or {}).get("city"),
        "origin": (doc.get("origin") or {}).get("city"),
        "start_date": doc.get("start_date"),
        "end_date": doc.get("end_date"),
        "status": doc.get("status"),
        "purpose": doc.get("purpose"),
        "budget": S.money_text(budget.get("total_amount_minor"), budget.get("currency")) if budget else None,
    }
    if not brief:
        data["assumptions"] = doc.get("assumptions") or []
        data["notes"] = doc.get("notes")
        data["travelers"] = doc.get("travelers") or []
        data["source_quote"] = (doc.get("source") or {}).get("quote")
    return {k: v for k, v in data.items() if v not in (None, "", [])}


def trip_query(args):
    """按条件查行程。"""
    store = travel_store.Store()
    if not store.online and store.error:
        pass                                  # 离线时用本地兜底，行为一致

    city = (args.get("city") or "").strip() or None
    year = str(args.get("year") or "").strip() or None
    month = args.get("month")
    status = (args.get("status") or "").strip() or None
    workspace = (args.get("workspace") or "").strip() or None
    start_from = (args.get("start_from") or "").strip() or None
    start_to = (args.get("start_to") or "").strip() or None

    rows = store.query_trips(city=city, year=year, month=month, status=status,
                             workspace=workspace, start_from=start_from,
                             start_to=start_to, limit=int(args.get("limit") or 20))
    if not rows:
        return json.dumps({"found": 0, "note": "差旅库里没有匹配的行程。不要编造，直接告诉用户没查到。"},
                          ensure_ascii=False)

    out = {
        "found": len(rows),
        "filters": {k: v for k, v in {"city": city, "year": year, "month": month,
                                      "status": status, "workspace": workspace,
                                      "start_from": start_from,
                                      "start_to": start_to}.items() if v},
        "trips": [_fmt_trip(doc, brief=args.get("brief", True)) for doc in rows],
        "note": "数据来自结构化差旅库（用户确认过的事实）；金额单位见每个字段。"
                + ("唯一匹配，就是用户说的那一趟，可以直接用 trip_detail 看细节。"
                   if len(rows) == 1 else ""),
    }
    return json.dumps(out, ensure_ascii=False)


def trip_detail(args):
    """看一次行程的全部细节：预订、未决问题、变更记录。"""
    trip_id = (args.get("trip_id") or "").strip()
    if not trip_id:
        return json.dumps({"error": "需要 trip_id，可先用 trip_query 查出来"}, ensure_ascii=False)

    store = travel_store.Store()
    bundle = store.trip_bundle(trip_id)
    trip = bundle.get("trip")
    if not trip:
        return json.dumps({"error": "没有这个 trip_id：%s" % trip_id}, ensure_ascii=False)

    bookings = []
    for b in bundle.get("bookings") or []:
        cost = b.get("cost") or {}
        bookings.append({
            "title": b.get("title"), "kind": b.get("kind"), "status": b.get("status"),
            "check_in": b.get("check_in"), "check_out": b.get("check_out"),
            "nights": b.get("nights"), "rooms": b.get("room_count"),
            "breakfast_included": b.get("breakfast_included"),
            "total": S.money_text(cost.get("total_amount_minor"), cost.get("currency")) if cost else None,
            "paid": S.money_text(cost.get("paid_amount_minor"), cost.get("currency")) if cost else None,
            "payment_status": cost.get("payment_status"),
            "confirmation_no": (b.get("supplier_confirmation") or {}).get("confirmation_no"),
        })

    out = {
        "trip": _fmt_trip(trip, brief=False),
        "bookings": bookings,
        "open_questions": [{"question": q.get("question"), "blocking": q.get("blocking")}
                           for q in bundle.get("open_questions") or []],
        "changes": [{"field": c.get("field_path"), "old": c.get("old_value"),
                     "new": c.get("new_value"), "at": c.get("changed_at")}
                    for c in bundle.get("changes") or []][:10],
        "note": "空字段代表「没有记录」，不等于「否」。",
    }
    return json.dumps(out, ensure_ascii=False)


def focus_on(args):
    """显式声明「当前在说这一趟」，供后续指代使用。"""
    trip_id = (args.get("trip_id") or "").strip()
    if not trip_id:
        return json.dumps({"error": "需要 trip_id"}, ensure_ascii=False)
    store = travel_store.Store()
    doc = store.get("trips", trip_id)
    if not doc:
        return json.dumps({"error": "没有这个 trip_id：%s" % trip_id}, ensure_ascii=False)
    city = (doc.get("destination") or {}).get("city") or "?"
    return json.dumps({"focused": trip_id, "title": doc.get("title"),
                       "city": city, "start_date": doc.get("start_date"),
                       "note": "已记录为当前关注对象，后续『它/这趟』都指它。"},
                      ensure_ascii=False)


FUNCS = {"trip_query": trip_query, "trip_detail": trip_detail, "focus_on": focus_on}

TOOLS = [
    {
        "type": "function",
        "name": "trip_query",
        "description": (
            "查询用户已记录的**差旅事实**（结构化）：去过/计划去哪、什么时候、预算、状态。\n"
            "什么时候用：问『几次』『哪几次』『什么时候』『多少钱』『还去不去』这类需要准确计数或比较的问题。\n"
            "返回里的 `found` / `by_status` 就是准确计数，直接引用，不要自己数 trips 数组。\n"
            "**一次问一趟**：用户说『3 月那趟』就给 month，说『巴黎那次』就给 city，"
            "不要为了保险把全部行程都查出来——那会把别的行程混进答案。\n"
            "什么时候别用：问『当时是怎么说的』这种要原话的，用 recall。\n"
            "两者都可以先查 trip_query：它有数据就不用再翻会话。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "目的地城市，如 东京"},
                "year": {"type": "string", "description": "年份，如 2026"},
                "month": {"type": "integer",
                          "description": "月份 1-12。用户说『3 月那趟』时必须传，否则会把全年都查出来"},
                "start_from": {"type": "string",
                               "description": "起始日期下界 YYYY-MM-DD（含），用于『接下来』『这个月以后』"},
                "start_to": {"type": "string",
                             "description": "起始日期上界 YYYY-MM-DD（含）"},
                "status": {"type": "string",
                           "description": "planning / confirmed / in_progress / completed / cancelled"},
                "workspace": {"type": "string", "description": "限定工作区，默认全部"},
                "limit": {"type": "integer", "description": "最多返回几条，默认 20"},
                "brief": {"type": "boolean", "description": "true 只看概要（默认），false 带假设与出处"},
            },
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "focus_on",
        "description": (
            "显式声明「当前在说这一趟」。\n"
            "什么时候用：用户用『它』『这趟』而你不确定指哪一趟时；或用户显式切换话题到另一趟。\n"
            "平时不用调——查 trip_detail 会自动记为当前关注。"
        ),
        "parameters": {
            "type": "object",
            "properties": {"trip_id": {"type": "string", "description": "要锁定为当前关注的 trip_id"}},
            "required": ["trip_id"],
        },
    },
    {
        "type": "function",
        "name": "trip_detail",
        "description": (
            "查看某一次行程的细节：酒店/机票等预订、费用与支付状态、未决问题、字段变更历史。\n"
            "什么时候用：用户想深入某一次行程，或要核对预算、已付未付。\n"
            "**只查用户当前问的那一趟**。上一轮已经确定对象（例如刚查过某趟），"
            "后续『它』『这趟』『这里』都指它，不要再去查别的行程。\n"
            "**问『原来定在什么时候』『改过没有』必须用这个**——改期历史存在变更记录里，"
            "检索原文查不到。"
        ),
        "parameters": {
            "type": "object",
            "properties": {"trip_id": {"type": "string", "description": "trip_query 返回的 trip_id"}},
            "required": ["trip_id"],
        },
    },
]