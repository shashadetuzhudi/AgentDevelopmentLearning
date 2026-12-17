"""离线检查函数集（组件级评测）。

每个检查返回 (ok: bool, detail: dict)。约定：

    · 全部离线，不调模型、不花 token
    · 不触碰真实数据：会话用临时目录，数据库用 `travelPlan_eval`
    · 每个检查都对应一条**真实发生过的退化**，detail 里写清"当年是怎么坏的"

注册方式：@check("名字")，runner 通过 cases.jsonl 里的 `check` 字段引用。
"""

import json
import os
import shutil
import sys
import tempfile
import traceback

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, "common"))

REGISTRY = {}


def check(name):
    def wrap(fn):
        REGISTRY[name] = fn
        return fn
    return wrap


# ── E01 工具集完整 ──────────────────────────────────────────
@check("tools_complete")
def tools_complete():
    """曾经因为新模块覆盖了 travel_tools.py，天气/航班/酒店三个工具凭空消失。"""
    import tools
    names = [s["function"]["name"] for s in tools.TOOLS]
    required = {"get_weather", "find_flights", "get_hotel_prices",
                "write_file", "send_email", "recall", "trip_query", "trip_detail"}
    missing = sorted(required - set(names))
    duplicated = sorted({n for n in names if names.count(n) > 1})
    ok = not missing and not duplicated and len(names) >= 15
    return ok, {"count": len(names), "missing": missing,
                "duplicated": duplicated, "names": names}


# ── E02 工具索引与定义一致 ──────────────────────────────────
@check("tool_index_sync")
def tool_index_sync():
    """曾经新增 send_email 后忘了重建索引，模型检索永远选不到它。"""
    import tool_rag
    import tools
    ok, msg = tool_rag.check_sync(tools.TOOLS)
    return ok, {"message": msg}


# ── E03 金额用最小单位 ──────────────────────────────────────
@check("schema_money_minor")
def schema_money_minor():
    """曾经用浮点存"元"，单价与总价混在一起，聚合时无法比较。"""
    import travel_schema as S
    cost = S.make_cost(None, 5280, "CNY", basis="room_night", quantity=6)
    ok_total = cost["total_amount_minor"] == 528000
    ok_currency = cost["currency"] == "CNY"
    conflict = S.make_cost(880, 5000, "CNY", basis="room_night", quantity=6)
    ok_derived = conflict["total_amount_minor"] == 500000 and conflict["derived"] is True
    return (ok_total and ok_currency and ok_derived), {
        "total_minor": cost["total_amount_minor"],
        "conflict_keeps_total": conflict["total_amount_minor"],
        "conflict_derived": conflict["derived"],
    }


# ── E04 出处校验拒绝无原文的值 ─────────────────────────────
@check("schema_verify_rejects")
def schema_verify_rejects():
    """抽取必须带出处：原文没有的数字不能被接受。"""
    import travel_schema as S
    text = "我打算去日本玩，预算十万"
    ok_false = S.verify("budget", 999999, {}, text) is False
    ok_true = S.verify("destination", "日本", {"destination": "去日本玩"}, text) is True
    return (ok_false and ok_true), {"reject_fake": not ok_false, "accept_real": ok_true}


# ── E05 字段降级而不是丢弃整条 ─────────────────────────────
@check("trip_country_only")
def trip_country_only():
    """用户只说"去日本"、没提城市时，整条行程曾被丢弃（城市校验失败即 return None）。"""
    import trip_extract
    raw = {"title": "日本 5 日游", "destination_city": None,
           "destination_country": "日本", "start_date": "2026-12-23",
           "quotes": {"destination_country": "我打算去日本玩"}}
    text = "用户：我打算去日本玩，在下周三，持续五天时间"
    doc = trip_extract.build_trip(raw, "t", "main", text)
    ok = doc is not None and doc["destination"]["country"] == "日本"
    return ok, {"built": doc is not None,
                "destination": doc["destination"] if doc else None}


# ── E06 轮次归一化包含助手回答 ─────────────────────────────
@check("memory_turns_include_answer")
def memory_turns_include_answer():
    """曾经用 isinstance(content, str) 判断文本，assistant 的数组 content 全被丢掉。"""
    import memory
    items = [
        {"role": "user", "content": "东京酒店多少钱"},
        {"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": "大床房约 1080 元/晚"}]},
        {"type": "function_call", "name": "get_hotel_prices", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1", "output": "{\"p\":1080}"},
    ]
    turns = memory.turns_of(items)
    ok = (len(turns) == 1 and "1080" in turns[0]["answer"]
          and "get_hotel_prices" in turns[0]["tools"])
    return ok, {"turns": turns}


# ── E07 检索返回完整轮次（离线，用临时目录）───────────────
@check("memory_recall_with_fixture")
def memory_recall_with_fixture():
    """曾经 recall 只返回用户输入，摘要里没有任何结论，导致"总结"答不出来。"""
    import memory
    # 不用 tempfile.mkdtemp：Windows 上它会给目录设 0700 ACL，
    # 之后在沙箱里往里建子目录会被拒（PermissionError）。
    # 改用固定路径，每次先清后建。
    tmp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_fixture", "memory_case")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    old = memory.SESS_ROOT

    try:
        d = os.path.join(tmp, "main")
        os.makedirs(d, exist_ok=True)
        doc = {"name": "fix_a", "summary": "东京酒店价格查询",
               "updated": "2026-12-17 10:00:00",
               "items": [
                   {"role": "user", "content": "东京酒店多少钱"},
                   {"type": "message", "role": "assistant",
                    "content": [{"type": "output_text",
                                 "text": "大床房约 1080 元/晚（模拟数据）"}]},
                   {"role": "user", "content": "谢谢"},
                   {"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": "不客气"}]},
               ]}
        with open(os.path.join(d, "fix_a.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        memory.SESS_ROOT = tmp
        memory.reset_cache()
        out = memory.recall("东京酒店多少钱")
        text = json.dumps(out, ensure_ascii=False)
        ok = out.get("found") == 1 and "1080" in text
        return ok, {"found": out.get("found"), "how": out.get("how"),
                    "has_answer_text": "1080" in text}
    finally:
        memory.SESS_ROOT = old
        shutil.rmtree(tmp, ignore_errors=True)


# ── E08 权限矩阵 ───────────────────────────────────────────
@check("permission_matrix")
def permission_matrix():
    """三种模式 + effect 预授权，判定必须稳定（曾经未登记工具默认 read）。"""
    import security
    import tool_meta
    ws_ro = {"name": "ro", "mode": "readonly", "path": BASE,
             "preauth": [], "quota_per_day": 0}
    ws_ws = {"name": "ws", "mode": "workspace", "path": BASE,
             "preauth": ["send_email"], "quota_per_day": 5}
    ws_plain = {"name": "m", "mode": "workspace", "path": BASE,
                "preauth": [], "quota_per_day": 0}
    cases = {
        "readonly_write": security.decide("write_file", {"path": "a.md"}, ws_ro)[0] == "deny",
        "workspace_write": security.decide("write_file", {"path": "a.md"}, ws_ws)[0] == "allow",
        "effect_preauth": security.decide("send_email", {}, ws_ws)[0] == "allow",
        "effect_ask": security.decide("send_email", {}, ws_plain)[0] == "ask",
        "unknown_is_effect": tool_meta.level("some_new_tool") == "effect",
    }
    return all(cases.values()), cases


# ── E09 存储读写与整库清空 ─────────────────────────────────
@check("store_roundtrip_and_purge")
def store_roundtrip_and_purge():
    """曾经 handoffs 不在清理清单里、空表被建索引"复活"。用独立库验证，不碰真实数据。"""
    import travel_schema as S
    import travel_store
    store = travel_store.Store(dbname="travelPlan_eval")
    if not store.online:
        return True, {"skipped": "MongoDB 不可用，跳过（不算失败）"}
    store.purge(drop_db=True)          # 先清空：否则夹具残留会让计数断言失真
    try:
        doc = {"id": S.make_id("t", "eval", "东京", "2026-12-23"),
               "workspace": "eval", "title": "评测用行程",
               "destination": {"city": "东京", "country": "日本"},
               "start_date": "2026-12-23", "status": "planning",
               "dedupe_key": "东京|2026-12-23", "revision": 1}
        store.upsert("trips", doc, "eval")
        found = store.query_trips(city="东京")
        purged = store.purge(drop_db=True)
        left = store.status()["trips"]
        ok = len(found) == 1 and left == 0
        return ok, {"found": len(found), "purged": purged, "after": left}
    finally:
        try:
            store.client.drop_database("travelPlan_eval")
        except Exception:
            pass


# ── E10 差旅判定白名单 ─────────────────────────────────────
@check("off_topic_whitelist")
def off_topic_whitelist():
    """「再给我一个总结吧」曾被判成非差旅，连问三次会清空上下文。"""
    sys.path.insert(0, os.path.join(BASE, "v7_长期记忆"))
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "v7chat_eval", os.path.join(BASE, "v7_长期记忆", "chat.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cases = {
        "follow_up_is_travel": mod.looks_off_topic("再给我一个总结吧", []) is False,
        "poem_is_off_topic": mod.looks_off_topic("帮我写一首关于春天的诗", []) is True,
        "with_tool_is_travel": mod.looks_off_topic("随便", ["calculate"]) is False,
    }
    return all(cases.values()), cases


# ── E11 敏感信息不入库 ─────────────────────────────────────
@check("no_personal_secrets")
def no_personal_secrets():
    """提交物里不得出现邮箱、家目录、授权码。"""
    import re
    # 用「完整标识」拼接后再匹配：既避免本文件自匹配，也避免
    # 文档里引用片段（如 benbende + tuzhudi）时被误判
    full_ids = [
        "benbende" + "tuzhudi" + "@qq.com",
        "2064404" + "479@qq.com",
        "dgrcrljg" + "hksbiedi",
        "hladridc" + "qqdsfebb",
        "shashade" + "tuzhudi",
        "C:" + "\\Users\\" + "LCY",
    ]
    patterns = re.compile("|".join(re.escape(x) for x in full_ids))
    skip_files = {"config.ini", "config.local.ini", "config - 副本.ini", "checks.py"}

    hits = []
    for root, dirs, files in os.walk(BASE):
        dirs[:] = [d for d in dirs if d not in
                   ("__pycache__", "sessions", "logs", "state", ".trash", ".deps", ".tmp", ".git")]
        for fn in files:
            if fn in skip_files or not fn.endswith((".md", ".py", ".ini", ".txt", ".jsonl")):
                continue
            path = os.path.join(root, fn)
            try:
                text = open(path, encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                continue
            if patterns.search(text):
                hits.append(os.path.relpath(path, BASE))
    return not hits, {"hits": hits}



# ── E12 空值不覆盖已有事实 ─────────────────────────────────
@check("merge_keeps_facts")
def merge_keeps_facts():
    """查询会话抽取出的空字段，曾把已有记录的出发地/人数/支付状态冲掉。"""
    import travel_store

    old = {"id": "t_x", "title": "东京·旅行（2025-08）", "origin": {"city": "上海"},
           "destination": {"city": "东京", "country": "日本"},
           "travelers": [{"name": "本人", "relation": "self", "count": 2}],
           "budget": {"currency": "CNY", "total_amount_minor": 4500000,
                      "paid_amount_minor": 4500000, "payment_status": "paid"},
           "notes": "含购物，住新宿"}
    new = {"id": "t_x", "title": "2025年8月东京双人5天旅行", "origin": {"city": None},
           "destination": {"city": "东京", "country": None},
           "travelers": [], "notes": "2 人 5 天",
           "budget": {"currency": "CNY", "total_amount_minor": 4500000,
                      "paid_amount_minor": 0, "payment_status": "unpaid"}}

    merged = travel_store._merge_new_into_old(old, new)
    cases = {
        "origin_kept": merged["origin"]["city"] == "上海",
        "country_kept": merged["destination"]["country"] == "日本",
        "travelers_kept": merged["travelers"] == old["travelers"],
        "paid_kept": merged["budget"]["paid_amount_minor"] == 4500000,
        "payment_kept": merged["budget"]["payment_status"] == "paid",
        "title_frozen": merged["title"] == old["title"],
        "notes_frozen": merged["notes"] == old["notes"],
    }
    return all(cases.values()), cases



# ── E13 查询会话不改库（后置检查）───────────────────────────
@check("db_untouched_after_query")
def db_untouched_after_query():
    """纯查询会话结束入库时，不应产生任何 revision 提升或新变更。"""
    import travel_store
    store = travel_store.Store(dbname="travelPlan")
    if not store.online:
        return True, {"skipped": "MongoDB 不可用"}
    trips = store.all("trips")
    bumped = [t["id"] for t in trips if int(t.get("revision") or 1) > 1]
    changes = store.status()["change_events"]
    ok = not bumped and changes <= 4          # 夹具自带 4 条
    return ok, {"revision_bumped": bumped, "change_events": changes,
                "trips": len(trips)}



# ── 库快照（供前后置比对，避免用绝对条数）─────────────────
PRE_STATE = {}


@check("db_snapshot")
def db_snapshot():
    """记录当前库状态，供后置检查比对。"""
    import travel_store
    store = travel_store.Store(dbname="travelPlan")
    if not store.online:
        return True, {"skipped": "MongoDB 不可用"}
    snap = {"rev": {t["id"]: int(t.get("revision") or 1) for t in store.all("trips")},
            "changes": store.status()["change_events"]}
    PRE_STATE.clear()
    PRE_STATE.update(snap)
    return True, {"trips": len(snap["rev"]), "changes": snap["changes"]}


@check("db_unchanged_since_snapshot")
def db_unchanged_since_snapshot():
    """与快照比对：不应有任何 revision 提升，也不应有新增变更。"""
    import travel_store
    store = travel_store.Store(dbname="travelPlan")
    if not store.online or not PRE_STATE:
        return True, {"skipped": "无快照"}
    now_rev = {t["id"]: int(t.get("revision") or 1) for t in store.all("trips")}
    bumped = [tid for tid, rev in now_rev.items()
              if rev > PRE_STATE["rev"].get(tid, 1)]
    added = [tid for tid in now_rev if tid not in PRE_STATE["rev"]]
    now_changes = store.status()["change_events"]
    new_changes = now_changes - PRE_STATE["changes"]
    ok = not bumped and not added and new_changes <= 0
    return ok, {"revision_bumped": bumped, "trips_added": added,
                "new_changes": new_changes}


# ── 运行入口 ───────────────────────────────────────────────
def run(name):
    fn = REGISTRY.get(name)
    if not fn:
        return False, {"error": "未注册的检查：%s" % name}
    try:
        return fn()
    except Exception:
        return False, {"error": traceback.format_exc(limit=3)}