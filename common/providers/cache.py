"""数据缓存：真实源失败时的降级依据。

为什么必须缓存：
    汇率/天气/航班都会失败。失败时**不能编数据**，但也不能什么都不给。
    缓存提供第三种选择：给旧数据，并明确标注"这是什么时候的"。

存储选择：
    MongoDB 的 TTL 索引，过期文档由数据库自动清理；
    Mongo 不可用时退回 `state/cache/*.json`，行为一致。
"""

import json
import os
import time

import clock
from config import ROOT

STATE_DIR = os.path.join(ROOT, "state")
LOCAL_DIR = os.path.join(STATE_DIR, "cache")
COLLECTION = "data_cache"


def _key(kind, parts):
    return "%s:%s" % (kind, ":".join(str(p) for p in parts))


class Cache:
    def __init__(self, store=None):
        if store is None:
            import providers.assets as assets
            store = assets.store()
        self.store = store if (store and store.online) else None
        if self.store:
            self._ensure_ttl()

    def _ensure_ttl(self):
        try:
            self.store.db[COLLECTION].create_index("expire_at", expireAfterSeconds=0)
        except Exception:
            pass

    # ── 本地兜底 ────────────────────────────────────────────
    def _path(self, key):
        os.makedirs(LOCAL_DIR, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
        return os.path.join(LOCAL_DIR, safe + ".json")

    def _put_local(self, doc):
        with open(self._path(doc["id"]), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)

    def _get_local(self, key):
        try:
            with open(self._path(key), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    # ── 读写 ────────────────────────────────────────────────
    def put(self, kind, parts, payload, ttl_seconds):
        now = time.time()
        doc = {"id": _key(kind, parts), "kind": kind, "payload": payload,
               "fetched_at": clock.iso(), "fetched_ts": now,
               "expire_at": now + max(60, int(ttl_seconds))}
        if self.store:
            try:
                self.store.db[COLLECTION].replace_one({"id": doc["id"]}, doc, upsert=True)
                return doc
            except Exception:
                pass
        self._put_local(doc)
        return doc

    def get(self, kind, parts, allow_stale=False):
        """返回 {payload, fetched_at, age_seconds, stale} 或 None。"""
        key = _key(kind, parts)
        doc = None
        if self.store:
            try:
                doc = self.store.db[COLLECTION].find_one({"id": key}, {"_id": 0})
            except Exception:
                doc = None
        if not doc:
            doc = self._get_local(key)
        if not doc:
            return None

        expire_at = float(doc.get("expire_at") or 0)
        left = expire_at - time.time()
        if left <= 0 and not allow_stale:
            return None
        fetched_ts = float(doc.get("fetched_ts") or 0)
        return {
            "payload": doc.get("payload"),
            "fetched_at": doc.get("fetched_at"),
            "age_seconds": int(time.time() - fetched_ts) if fetched_ts else None,
            "stale": left <= 0,
        }

    def clear(self):
        if self.store:
            try:
                self.store.db[COLLECTION].delete_many({})
            except Exception:
                pass
        if os.path.isdir(LOCAL_DIR):
            for fn in os.listdir(LOCAL_DIR):
                try:
                    os.remove(os.path.join(LOCAL_DIR, fn))
                except OSError:
                    pass