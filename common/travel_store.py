"""差旅记忆存储（MongoDB），按实体分集合。

集合：
    trips            行程主表（内嵌 travelers / budgets / assumptions）
    bookings         预订项（酒店/交通/活动，三合一 + kind）
    open_questions   未决问题
    change_events    字段级变更日志
    summaries        摘要（含交接卡）

规则：
    · id 确定性（travel_schema.make_id），重复抽取不会产生重复文档
    · upsert 前逐字段 diff，变化写 change_events，**不静默覆盖**
    · Mongo 不可用时退回 state/travel_local/*.jsonl
"""

import json
import os

import travel_schema as S
from config import ROOT

STATE_DIR = os.path.join(ROOT, "state")
LOCAL_DIR = os.path.join(STATE_DIR, "travel_local")
COLLECTIONS = ("trips", "bookings", "open_questions", "change_events", "summaries")

# 只对这些字段记变更。其余（source/updated_at/assumptions/notes…）变化不写日志，
# 否则"重复抽取同一行程"会刷出几十条无意义变更。
COMPARE_FIELDS = {
    "trips": ("destination", "origin", "start_date", "end_date",
              "status", "purpose", "budget", "travelers"),
    "bookings": ("title", "status", "check_in", "check_out", "nights",
                 "room_count", "guest_count", "cost", "supplier_confirmation"),
    "open_questions": ("question", "blocking", "status"),
}
LEGACY = ("handoffs",)          # v7.3 的旧集合，清理时一并删掉


def _load_deps():
    import sys
    deps = os.path.join(ROOT, ".deps")
    if os.path.isdir(deps) and deps not in sys.path:
        sys.path.insert(0, deps)



EMPTY = (None, "", [], {})

# 支付状态只能往前走，不能被一次无关的抽取改回 unpaid
PAY_RANK = {"unpaid": 0, "deposit_paid": 1, "paid": 2,
            "refund_pending": 2, "refunded": 3}


def _merge_new_into_old(old, new, depth=0):
    """把抽取结果合并到既有文档上，规则是「宁可不改，也不要用空值冲掉事实」。

    为什么需要：
        模型每次抽取只看得到本轮对话。用户没提"从上海出发"，抽取就给 None；
        没提人数，就给 []；没提支付状态，就默认 unpaid。
        如果直接覆盖，一条完整记录会被一次无关的查询会话削掉一半字段。

    规则：
        1. 新值为空、旧值非空 → 保留旧值
        2. title / notes：旧值非空 → 保留旧值（避免模型措辞漂移）
        3. 字典（如 budget / destination）逐子字段套用规则 1
        4. 其余：新值非空则覆盖
    """
    out = dict(new)
    for key, value in new.items():
        if key in ("id", "created_at", "updated_at", "revision"):
            continue
        old_value = old.get(key)

        if isinstance(value, dict) and isinstance(old_value, dict):
            merged = dict(value)
            for sub, sub_value in value.items():
                old_sub = old_value.get(sub)
                if sub_value in EMPTY and old_sub not in EMPTY:
                    merged[sub] = old_sub
            # 金额与支付状态不允许被降级（0 元 / unpaid 曾冲掉已付 4,500 元）
            if "paid_amount_minor" in merged:
                merged["paid_amount_minor"] = max(
                    int(merged.get("paid_amount_minor") or 0),
                    int(old_value.get("paid_amount_minor") or 0))
            if "payment_status" in merged:
                old_rank = PAY_RANK.get(old_value.get("payment_status"), -1)
                new_rank = PAY_RANK.get(merged.get("payment_status"), -1)
                if old_rank > new_rank:
                    merged["payment_status"] = old_value.get("payment_status")
            out[key] = merged
            continue

        if key in ("title", "notes") and old_value not in EMPTY:
            out[key] = old_value
            continue

        if value in EMPTY and old_value not in EMPTY:
            out[key] = old_value

    return out

class Store:
    def __init__(self, uri=None, dbname=None, timeout_ms=4000):
        from config import MONGO
        self.uri = uri or MONGO["uri"]
        self.dbname = dbname or MONGO["db"]
        self.client = None
        self.db = None
        self.error = None
        if MONGO["enabled"]:
            self._connect()

    # ── 连接 ────────────────────────────────────────────────
    def _connect(self):
        try:
            _load_deps()
            from pymongo import MongoClient
            self.client = MongoClient(self.uri, serverSelectionTimeoutMS=4000)
            self.client.admin.command("ping")
            self.db = self.client[self.dbname]
            self._indexed = False
        except Exception as e:
            self.client, self.db = None, None
            self.error = "%s: %s" % (type(e).__name__, str(e)[:120])

    def _ensure_indexes(self):
        """首次写入时才建索引。

        建索引会隐式创建集合，如果在连接时就建，会导致「刚清空的库又冒出空表」。
        """
        if getattr(self, "_indexed", False):
            return
        try:
            self.db.trips.create_index([("workspace", 1), ("start_date", -1)])
            self.db.trips.create_index([("destination.city", 1), ("start_date", 1)])
            self.db.bookings.create_index([("trip_id", 1), ("kind", 1)])
            self.db.change_events.create_index([("entity_id", 1), ("changed_at", 1)])
            self.db.open_questions.create_index([("trip_id", 1), ("status", 1)])
            self._indexed = True
        except Exception:
            pass

    @property
    def online(self):
        return self.db is not None

    def status(self):
        return {"online": self.online, "db": self.dbname, "uri": self.uri,
                "error": self.error, **{c: self.count(c) for c in COLLECTIONS}}

    # ── 本地兜底 ────────────────────────────────────────────
    def _path(self, coll):
        return os.path.join(LOCAL_DIR, coll + ".jsonl")

    def _local_rows(self, coll):
        path = self._path(coll)
        if not os.path.exists(path):
            return []
        out = []
        for line in open(path, encoding="utf-8"):
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def _local_write(self, coll, doc):
        os.makedirs(LOCAL_DIR, exist_ok=True)
        with open(self._path(coll), "a", encoding="utf-8") as f:
            f.write(json.dumps(doc, ensure_ascii=False) + "\n")

    # ── 基础读写 ────────────────────────────────────────────
    def count(self, coll):
        if self.online:
            try:
                return self.db[coll].count_documents({})
            except Exception as e:
                self.error = str(e)[:120]
        return len({r.get("id") for r in self._local_rows(coll)})

    def all(self, coll, limit=500):
        if self.online:
            try:
                return list(self.db[coll].find({}, {"_id": 0}).limit(limit))
            except Exception as e:
                self.error = str(e)[:120]
        latest = {}
        for row in self._local_rows(coll):
            latest[row.get("id")] = row
        return list(latest.values())[:limit]

    def find(self, coll, flt, limit=200):
        if self.online:
            try:
                return list(self.db[coll].find(flt, {"_id": 0}).limit(limit))
            except Exception as e:
                self.error = str(e)[:120]
                return []
        return [r for r in self.all(coll) if all(r.get(k) == v for k, v in flt.items())][:limit]

    def get(self, coll, _id):
        rows = self.find(coll, {"id": _id}, 1)
        return rows[0] if rows else None

    # ── 写入（带字段级 diff）────────────────────────────────
    def upsert(self, coll, doc, session_id=None):
        """按 id 合并。返回 (doc, action)；action ∈ inserted / updated / unchanged。"""
        doc = dict(doc)
        doc.setdefault("revision", 1)
        doc["updated_at"] = S.now()

        old = self.get(coll, doc["id"])
        if not old:
            doc["created_at"] = doc["updated_at"]
            self._write(coll, doc, insert=True)
            return doc, "inserted"

        doc = _merge_new_into_old(old, doc)          # 空值不覆盖已有事实
        changed = self._diff(coll, doc["id"], old, doc, session_id)
        if not changed:
            return old, "unchanged"

        doc["revision"] = int(old.get("revision") or 1) + 1
        doc["created_at"] = old.get("created_at") or doc["updated_at"]
        self._write(coll, doc, insert=False)
        return doc, "updated"

    def _diff(self, coll, _id, old, new, session_id):
        """逐字段比对新旧，变化写 change_events。只比一层与内嵌一层。"""
        events = []
        allowed = COMPARE_FIELDS.get(coll)
        for key, value in new.items():
            if allowed is not None and key not in allowed:
                continue
            if key in ("updated_at", "revision", "created_at"):
                continue
            before = old.get(key)
            if before == value:
                continue
            if isinstance(before, dict) and isinstance(value, dict):
                for sub, sub_value in value.items():
                    if before.get(sub) != sub_value:
                        events.append((key + "." + sub, before.get(sub), sub_value))
            elif isinstance(before, list) and isinstance(value, list) and before == value:
                continue
            else:
                events.append((key, before, value))

        for path, before, after in events:
            self._write("change_events", {
                "id": S.make_id("c", _id, path, S.now(), after),
                "entity_type": coll.rstrip("s") if coll != "trips" else "trip",
                "entity_id": _id,
                "field_path": path,
                "old_value": before,
                "new_value": after,
                "changed_at": S.now(),
                "source": S.make_source(session_id or "-", [], "", "agent"),
            }, insert=True)
        return events

    def _write(self, coll, doc, insert):
        self._ensure_indexes()
        doc = dict(doc)
        doc.setdefault("id", S.make_id("x", json.dumps(doc, sort_keys=True)[:80]))
        if self.online:
            try:
                if insert:
                    self.db[coll].replace_one({"id": doc["id"]}, doc, upsert=True)
                else:
                    self.db[coll].replace_one({"id": doc["id"]}, doc, upsert=True)
                return
            except Exception as e:
                self.error = str(e)[:120]
        self._local_write(coll, doc)

    # ── 清空 ────────────────────────────────────────────────
    def purge(self, drop_db=False):
        """清空差旅数据。

        drop_db=True  整个数据库删掉（连空壳一起消失）
        drop_db=False 只 drop 集合，数据库留着
        """
        removed = {}
        if self.online:
            if drop_db:
                try:
                    for coll in self.db.list_collection_names():
                        removed[coll] = self.db[coll].count_documents({})
                    self.client.drop_database(self.dbname)
                    self.db = self.client[self.dbname]
                    self._indexed = False
                except Exception as e:
                    self.error = str(e)[:120]
            else:
                for coll in COLLECTIONS + LEGACY:
                    try:
                        if coll in self.db.list_collection_names():
                            removed[coll] = self.db[coll].count_documents({})
                            self.db[coll].drop()
                    except Exception as e:
                        self.error = str(e)[:120]
        import shutil
        if os.path.isdir(LOCAL_DIR):
            shutil.rmtree(LOCAL_DIR, ignore_errors=True)
            removed["local_files"] = "deleted"
        return removed

    # ── 查询接口 ────────────────────────────────────────────
    def query_trips(self, city=None, year=None, month=None, status=None,
                    workspace=None, start_from=None, start_to=None, limit=20):
        flt = {}
        if workspace:
            flt["workspace"] = workspace
        if city:
            rows_city = self.find("trips", dict(flt, **{"destination.city": city}), limit * 3)
            rows_country = self.find("trips", dict(flt, **{"destination.country": city}), limit * 3)
            merged = {r.get("id"): r for r in rows_city + rows_country}
            rows = list(merged.values())
            if year:
                rows = [r for r in rows if str(r.get("start_date") or "").startswith(str(year))]
            rows.sort(key=lambda r: r.get("start_date") or "", reverse=True)
            return rows[:limit]
        if status:
            flt["status"] = status
        rows = self.find("trips", flt, limit * 3) if flt else self.all("trips", limit * 3)
        if year:
            rows = [r for r in rows if str(r.get("start_date") or "").startswith(str(year))]
        if month:
            mm = "-%02d-" % int(month)
            rows = [r for r in rows if mm in str(r.get("start_date") or "")]
        if start_from:
            rows = [r for r in rows if str(r.get("start_date") or "") >= start_from]
        if start_to:
            rows = [r for r in rows if str(r.get("start_date") or "") <= start_to]
        rows.sort(key=lambda r: r.get("start_date") or "", reverse=True)
        return rows[:limit]

    def trip_bundle(self, trip_id):
        """一次行程的全部附件：预订、未决问题、变更记录。"""
        return {
            "trip": self.get("trips", trip_id),
            "bookings": self.find("bookings", {"trip_id": trip_id}),
            "open_questions": self.find("open_questions", {"trip_id": trip_id}),
            "changes": self.find("change_events", {"entity_id": trip_id}),
        }