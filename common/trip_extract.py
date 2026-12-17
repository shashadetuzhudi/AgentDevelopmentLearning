"""从会话里抽取差旅实体（v7.4 重写）。

抽取流程：
    items → transcript（用户+助手+工具名）
         → 模型产出 JSON（trips / bookings / travelers / budgets / open_questions / assumptions / quotes）
         → 逐字段校验（值必须能在原文找到）
         → 组装实体 + 确定性 id
         → Store.upsert（字段级 diff 自动写 change_events）

铁律：**抽不到就留空，不做猜测性补全**。
模型自己的假设必须写进 `assumptions`（asserted_by=agent），不能混进事实字段。
"""

import json
import re

import memory
import travel_schema as S
from responses_loop import MODEL, output_text, post

PROMPT = """你是差旅信息抽取器。只从给定文本抽取**用户自己的差旅安排**，不推测、不补全。

输出严格 JSON：
{"trips":[{
  "title":"一句话概括",
  "destination_city":"城市名；用户只说国家（如日本）时留 null",
  "destination_country":"国家名，如 日本/英国/法国；不确定留 null",
  "origin_city":"出发城市，用户没说就留 null",
  "start_date":"YYYY-MM-DD",
  "end_date":"YYYY-MM-DD 或 null",
  "purpose":"出差|旅行",
  "status":"planning|confirmed|cancelled|completed",
  "notes":"其他约束",
  "budget":{"amount_yuan":数字,"currency":"CNY","category":"total"},
  "travelers":[{"name":"称呼","relation":"self|spouse|parent|child|friend|colleague|other","count":1}],
  "bookings":[{"kind":"lodging|flight|train|activity",
               "title":"如 春熙路XX酒店 / CA925",
               "city":"城市",
               "check_in":"YYYY-MM-DD 或 null","check_out":"YYYY-MM-DD 或 null",
               "nights":数字或null,"rooms":数字或null,"guests":数字或null,
               "room_type":"如 大床房",
               "breakfast_included":true|false|null,
               "quantity":数字或null,
               "unit_amount_yuan":数字或null,"total_amount_yuan":数字或null,
               "paid_yuan":数字或null,
               "payment_status":"unpaid|deposit_paid|paid|refunded",
               "status":"candidate|chosen|ordered|cancelled|completed",
               "confirmation_no":"有就写，没有留 null"}],
  "open_questions":[{"question":"...","blocking":true|false}],
  "assumptions":[{"field":"如 origin_city","value":"北京","reason":"用户没说，按常住城市推测"}],
  "quotes":{"字段路径":"原文片段"}
}]}

规则：
1. 抽不到的字段填 null，**不要猜**。相对日期（"下周三"）按文中"今天"换算成绝对日期。
2. `quotes` 里给关键字段的**逐字原文**（10~60 字）：destination_city 或 destination_country、start_date、end_date、
   budget.amount_yuan、每个 booking 的 title 与 total_amount_yuan。原文没有的字段必须填 null。
3. `assumptions` 只放**你不得已做的假设**（比如用户没说出发地而你要给方案），绝不放用户说过的事。
4. 闲聊、假设性问题（"如果我去…"）不算差旅。
5. 没有任何差旅信息时返回 {"trips": []}。
"""


HANDOFF_PROMPT = """你在为差旅助手生成「交接卡」：下一个会话读这张卡就能接上，不用翻历史。

输出严格 JSON：
{"goal": "这轮想达成什么（一句话）",
 "confirmed_facts": ["已确认的事实，带具体数字/日期"],
 "open_questions": ["还没解决的问题"],
 "constraints": ["用户的偏好与约束"],
 "next_steps": ["建议下一步"]}

规则：只写文本里出现过的内容，不要编造；每条 ≤40 字；没有差旅内容时返回 {"goal": null}。
"""


def transcript(items, limit=6000):
    lines = []
    for turn in memory.turns_of(items):
        lines.append("用户：" + turn["ask"])
        if turn["answer"]:
            lines.append("助手：" + turn["answer"][:400])
        if turn["tools"]:
            lines.append("（工具：" + "、".join(turn["tools"]) + "）")
    return "\n".join(lines)[:limit]


def _ask_json(instructions, text):
    data = post({"model": MODEL, "instructions": instructions,
                 "input": [{"role": "user", "content": text}], "store": False})
    raw = re.sub(r"^```(?:json)?|```$", "", (output_text(data) or "").strip(), flags=re.M).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < 0:
        return {}
    try:
        return json.loads(raw[start:end + 1])
    except ValueError:
        return {}


def _source(session, quotes, field, text, by="user"):
    quote = (quotes or {}).get(field)
    if quote and str(quote)[:20] not in text:
        quote = ""
    return S.make_source(session, [], quote or "", by)



def _existing_id(store, doc):
    """按 dedupe_key 查库：已有同城市+同日期的记录就复用它的 id。

    为什么需要：抽取生成的 id 是哈希值，与库里既有的 id 未必相同。
    若只按 id 判重，同一次行程会被反复插入（"查询会话把历史行程又写了一遍"）。
    """
    try:
        rows = store.find("trips", {"dedupe_key": doc.get("dedupe_key") or ""}, 1)
    except Exception:
        return None
    return rows[0]["id"] if rows else None


def build_trip(raw, session, workspace, text):
    """把一条原始 trip 转成入库文档；关键字段校验不过就返回 None。"""
    quotes = raw.get("quotes") or {}
    city = (raw.get("destination_city") or "").strip()
    country = (raw.get("destination_country") or "").strip()
    start = (raw.get("start_date") or "").strip()

    # 目的地：城市优先，没有城市就用国家；两者都没有才丢弃
    if city and not S.verify("destination_city", city, quotes, text):
        city = ""
    if not city and country and not S.verify("destination_country", country, quotes, text):
        country = ""
    if not city and not country:
        return None

    if start and not re.match(r"^\d{4}-\d{2}-\d{2}$", start):
        start = None

    place = city or country
    key = S.trip_key(workspace, place, start)
    trip_id = S.make_id("t", workspace, key)
    now = S.now()

    budget = None
    budget_raw = raw.get("budget") or {}
    if budget_raw.get("amount_yuan") not in (None, ""):
        if S.verify("budget.amount_yuan", budget_raw.get("amount_yuan"), quotes, text):
            budget = S.make_cost(None, budget_raw.get("amount_yuan"),
                                 budget_raw.get("currency") or "CNY",
                                 basis="total", payment_status="unpaid")

    assumptions = []
    for item in (raw.get("assumptions") or [])[:5]:
        if not isinstance(item, dict) or not item.get("field"):
            continue
        assumptions.append({"field": str(item.get("field"))[:40],
                            "value": str(item.get("value"))[:60],
                            "reason": str(item.get("reason"))[:80],
                            "source": S.make_source(session, [], "", "agent", now)})

    doc = {
        "id": trip_id,
        "workspace": workspace,
        "title": (raw.get("title") or "%s 行程" % place)[:60],
        "destination": {"city": city or None, "country": country or None},
        "origin": {"city": (raw.get("origin_city") or None)},
        "start_date": start,
        "end_date": (raw.get("end_date") or None),
        "timezone": "Asia/Shanghai",
        "purpose": raw.get("purpose") or None,
        "status": S.map_status(raw.get("status")),
        "budget": budget,
        "travelers": [t for t in (raw.get("travelers") or []) if isinstance(t, dict)][:6],
        "assumptions": assumptions,
        "dedupe_key": key,
        "merged_from": [],
        "source": _source(session, quotes, "destination_city" if city else "destination_country", text),
        "notes": (raw.get("notes") or None),
        "created_at": now, "updated_at": now, "revision": 1,
    }
    return doc


def build_bookings(raw, trip, session, text):
    quotes = raw.get("quotes") or {}
    out = []
    for item in (raw.get("bookings") or [])[:8]:
        if not isinstance(item, dict):
            continue
        title = (item.get("title") or "").strip()
        if not title:
            continue
        kind = item.get("kind") if item.get("kind") in S.BOOKING_KIND else "lodging"
        booking_id = S.make_id("b", trip["id"], kind, title)
        cost = None
        if any(item.get(k) not in (None, "") for k in
               ("total_amount_yuan", "unit_amount_yuan", "paid_yuan")):
            cost = S.make_cost(item.get("unit_amount_yuan"),
                               item.get("total_amount_yuan"),
                               item.get("currency") or "CNY",
                               basis="room_night" if kind == "lodging" else "person_trip",
                               quantity=item.get("quantity"),
                               paid_yuan=item.get("paid_yuan"),
                               payment_status=item.get("payment_status") or "unpaid")
        out.append({
            "id": booking_id,
            "trip_id": trip["id"],
            "workspace": trip["workspace"],
            "kind": kind,
            "title": title[:60],
            "status": item.get("status") if item.get("status") in S.BOOKING_STATUS else "candidate",
            "city": item.get("city") or trip["destination"].get("city") or trip["destination"].get("country"),
            "check_in": item.get("check_in") or None,
            "check_out": item.get("check_out") or None,
            "nights": item.get("nights"),
            "room_count": item.get("rooms"),
            "guest_count": item.get("guests"),
            "room_type": item.get("room_type"),
            "breakfast_included": item.get("breakfast_included"),
            "cost": cost,
            "supplier_confirmation": ({"confirmation_no": item.get("confirmation_no")}
                                      if item.get("confirmation_no") else None),
            "source": _source(session, quotes, "bookings.title", text),
            "created_at": S.now(), "updated_at": S.now(), "revision": 1,
        })
    return out


def build_open_questions(raw, trip, session):
    out = []
    for i, item in enumerate((raw.get("open_questions") or [])[:6], 1):
        if isinstance(item, str):
            item = {"question": item}
        if not isinstance(item, dict) or not item.get("question"):
            continue
        out.append({
            "id": S.make_id("q", trip["id"], i, item["question"]),
            "trip_id": trip["id"], "workspace": trip["workspace"],
            "question": str(item["question"])[:120],
            "blocking": bool(item.get("blocking")),
            "status": "open",
            "raised_by": "agent",
            "created_at": S.now(),
        })
    return out


def commit_session(store, items, session, workspace):
    """会话收尾：抽取 → 校验 → 入库。返回统计。"""
    text = transcript(items)
    if not text.strip():
        return {"trips": 0, "error": "会话为空"}

    data = _ask_json(PROMPT, text)
    raw_trips = data.get("trips") if isinstance(data, dict) else None
    stats = {"trips": 0, "bookings": 0, "questions": 0, "inserted": 0,
             "updated": 0, "unchanged": 0, "dropped": 0, "error": None}

    for raw in raw_trips or []:
        if not isinstance(raw, dict):
            continue
        trip = build_trip(raw, session, workspace, text)
        if not trip:
            stats["dropped"] += 1
            continue

        existing = _existing_id(store, trip)
        if existing:
            trip["id"] = existing            # 复用已有记录，避免重复插入
        _, action = store.upsert("trips", trip, session)
        stats["trips"] += 1
        if action == "inserted":
            stats["inserted"] += 1
        elif action == "updated":
            stats["updated"] += 1
        else:
            stats["unchanged"] = stats.get("unchanged", 0) + 1

        for booking in build_bookings(raw, trip, session, text):
            store.upsert("bookings", booking, session)
            stats["bookings"] += 1
        for question in build_open_questions(raw, trip, session):
            store.upsert("open_questions", question, session)
            stats["questions"] += 1

    return stats


def commit_handoff(store, items, session, workspace):
    """生成交接卡，写入 summaries（scope=handoff）。"""
    text = transcript(items)
    data = _ask_json(HANDOFF_PROMPT, text)
    if not isinstance(data, dict) or not data.get("goal"):
        return None
    card = {
        "id": S.make_id("s", session, workspace, "handoff"),
        "scope": "handoff",
        "session_id": session,
        "workspace": workspace,
        "goal": str(data.get("goal"))[:120],
        "confirmed_facts": [str(x)[:80] for x in (data.get("confirmed_facts") or [])][:8],
        "open_questions": [str(x)[:80] for x in (data.get("open_questions") or [])][:8],
        "constraints": [str(x)[:80] for x in (data.get("constraints") or [])][:8],
        "next_steps": [str(x)[:80] for x in (data.get("next_steps") or [])][:6],
        "created_at": S.now(),
    }
    if not (card["confirmed_facts"] or card["open_questions"] or card["constraints"]):
        return None
    store.upsert("summaries", card, session)
    return card