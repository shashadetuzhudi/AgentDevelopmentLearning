"""快照源：航班 / 酒店的离线数据。

为什么不实时抓：
    Apify 跑一次要 1~2 分钟，按小时/按次计费。
    "每次查询都触发一次抓取"在成本和延迟上都不可接受。

所以采用**采集快照**模式：

    collect.py 跑一次 actor  →  结果落库（flights / hotels 快照）
    find_flights / get_hotel_prices 读快照 → 超过 24 小时标 stale

快照带 `fetched_at`：数据可能不是最新的，但**一定说清是什么时候的**。
"""

import json
import os

import clock
from config import ROOT

STATE_DIR = os.path.join(ROOT, "state")
LOCAL_DIR = os.path.join(STATE_DIR, "snapshots")
TTL_HOURS = 24


def _store():
    """快照存在数据资产库（agent_data），不会随业务库重置被删。"""
    import providers.assets as assets
    return assets.store()


def _local_path(kind, key):
    os.makedirs(LOCAL_DIR, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
    return os.path.join(LOCAL_DIR, "%s_%s.json" % (kind, safe))


def save(kind, key, payload, meta=None):
    """写快照。kind ∈ flights / hotels。"""
    doc = {"id": "%s:%s" % (kind, key), "kind": kind, "key": key,
           "payload": payload, "fetched_at": clock.iso(),
           "meta": meta or {}}
    store = _store()
    if store:
        try:
            store.db["snapshots"].replace_one({"id": doc["id"]}, doc, upsert=True)
            return doc
        except Exception:
            pass
    with open(_local_path(kind, key), "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    return doc


def load(kind, key):
    """读快照，返回 {payload, fetched_at, stale, age_hours} 或 None。"""
    store = _store()
    doc = None
    if store:
        try:
            doc = store.db["snapshots"].find_one({"id": "%s:%s" % (kind, key)},
                                                 {"_id": 0})
        except Exception:
            doc = None
    if not doc:
        try:
            with open(_local_path(kind, key), encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            return None
    if not doc:
        return None

    age = clock.days_between(clock.iso(), doc.get("fetched_at") or "") * 24
    try:
        from datetime import datetime
        a = datetime.fromisoformat(clock.iso())
        b = datetime.fromisoformat(doc.get("fetched_at"))
        age = round((a - b).total_seconds() / 3600, 1)
    except (ValueError, TypeError):
        age = 999
    return {"payload": doc.get("payload"), "fetched_at": doc.get("fetched_at"),
            "age_hours": age, "stale": age > TTL_HOURS, "meta": doc.get("meta") or {}}


def status():
    store = _store()
    if store:
        try:
            rows = list(store.db["snapshots"].find({}, {"_id": 0, "kind": 1, "fetched_at": 1}))
            return {"backend": "mongo", "count": len(rows),
                    "kinds": sorted({r.get("kind") for r in rows if r.get("kind")})}
        except Exception:
            pass
    files = os.listdir(LOCAL_DIR) if os.path.isdir(LOCAL_DIR) else []
    return {"backend": "local", "count": len(files), "kinds": []}