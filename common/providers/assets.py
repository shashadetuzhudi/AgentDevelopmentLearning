"""数据资产库：快照与缓存放在**独立数据库**，与业务数据分开。

为什么分开：
    `reset_env.py` 重置环境时会清空业务库（回到测试基线）。
    但快照是**花钱采来的**、缓存是**降级依据**，不该被测试重置连带删掉。

    travelPlan  业务数据（行程/预订/问题/变更/摘要）—— 可重置
    agent_data  数据资产（快照/缓存/刷新记录）      —— 不重置
"""

import os

from config import ROOT

DEFAULT_DB = "agent_data"


def db_name():
    """数据资产库名，可用环境变量 AGENT_DATA_DB 覆盖。"""
    env = (os.environ.get("AGENT_DATA_DB") or "").strip()
    if env:
        return env
    try:
        from config import DATA
        return str(DATA.get("store_db") or DEFAULT_DB)
    except Exception:
        return DEFAULT_DB


def store():
    """连到数据资产库；Mongo 不可用时返回 None（调用方退回文件）。"""
    try:
        import travel_store
        s = travel_store.Store(dbname=db_name())
        return s if s.online else None
    except Exception:
        return None


def status():
    s = store()
    if not s:
        return {"backend": "local", "db": db_name()}
    try:
        return {"backend": "mongo", "db": db_name(),
                "collections": {c: s.db[c].count_documents({})
                                for c in s.db.list_collection_names()}}
    except Exception as e:
        return {"backend": "mongo", "db": db_name(), "error": str(e)[:80]}