"""夹具加载器：把 seed_*.json 灌进指定数据库。

为什么在线用例要用独立库：
    直接往真实 `travelPlan` 灌 33 条数据，跑完还得清，一旦中途失败就留下脏数据。
    统一用 `travelPlan_eval`：跑前灌、跑后 drop，真实库不受影响。

用法：
    python v8_评测\\fixtures.py                 # 只打印统计
    python v8_评测\\fixtures.py --apply         # 灌进 travelPlan_eval
    python v8_评测\\fixtures.py --clear         # 清掉 travelPlan_eval
"""

import argparse
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "common"))

EVAL_DB = "travelPlan_eval"


def load(name="seed_main"):
    path = os.path.join(FIXTURES, "%s.json" % name)
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def stats(data):
    trips = data.get("trips") or []
    return {
        "trips": len(trips),
        "bookings": len(data.get("bookings") or []),
        "changes": len(data.get("change_events") or []),
        "years": sorted({t["start_date"][:4] for t in trips}),
        "cancelled": sum(1 for t in trips if t["status"] == "cancelled"),
    }


def apply(store, data):
    """先清后灌。返回写入统计。"""
    store.purge(drop_db=True)
    written = {"trips": 0, "bookings": 0, "change_events": 0}
    for key, coll in (("trips", "trips"), ("bookings", "bookings"),
                      ("change_events", "change_events")):
        for doc in data.get(key) or []:
            store._write(coll, doc, insert=True)
            written[key] += 1
    return written


def open_store(dbname=None):
    import travel_store
    return travel_store.Store(dbname=dbname or EVAL_DB)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--clear", action="store_true")
    ap.add_argument("--name", default="seed_main")
    args = ap.parse_args()

    data = load(args.name)
    print("夹具：%s → %s" % (args.name, stats(data)))

    if args.clear:
        store = open_store()
        removed = store.purge(drop_db=True)
        print("已清空 %s：%s" % (EVAL_DB, removed or "（本来就是空的）"))
        return 0

    if args.apply:
        store = open_store()
        written = apply(store, data)
        print("已灌入 %s：%s" % (EVAL_DB, written))
        print("库状态：", store.status())
        return 0

    print("\n提示：加 --apply 灌入 %s，加 --clear 清空" % EVAL_DB)
    return 0


if __name__ == "__main__":
    sys.exit(main())