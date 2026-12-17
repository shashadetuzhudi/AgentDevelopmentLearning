"""一键还原基本环境快照（数据库 + 会话）。

做什么：
    1. 清空 travelPlan（真实库）与 travelPlan_eval（评测库）
    2. 重新灌入 fixtures/seed_main.json（33 行程 / 5 预订 / 4 变更）
    3. 清掉 sessions/main 下的会话（先归档到 .trash/reset-<时间>，不直接删）
    4. 用 seed_sessions.py 重建 10 个基准会话
    5. 校验条数并与快照对比，打印结果
    6. 顺便重新导出 Excel（可用 --no-export 跳过）

用法：
    python v8_评测\\reset_env.py            # 预览：只显示将要做什么
    python v8_评测\\reset_env.py --yes      # 真的执行
    python v8_评测\\reset_env.py --yes --keep-sessions   # 只重置库，不动会话

双击 `恢复环境.cmd` 等于 `--yes`。
"""

import argparse
import io
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(BASE, "common"))

import fixtures
import seed_sessions

SESS_DIR = os.path.join(BASE, "sessions", "main")
TRASH = os.path.join(BASE, ".trash")
EXPECTED = {"trips": 33, "bookings": 5, "change_events": 4, "sessions": 10}


def current_state():
    import travel_store
    store = travel_store.Store(dbname="travelPlan")
    st = store.status()
    n_sessions = len([f for f in os.listdir(SESS_DIR) if f.endswith(".json")]) \
        if os.path.isdir(SESS_DIR) else 0
    return {"trips": st["trips"], "bookings": st["bookings"],
            "change_events": st["change_events"], "sessions": n_sessions,
            "online": st["online"], "error": st["error"]}


def archive_sessions():
    """把现有会话挪到 .trash，避免直接删除。"""
    if not os.path.isdir(SESS_DIR):
        return 0
    files = [f for f in os.listdir(SESS_DIR) if f.endswith(".json")]
    if not files:
        return 0
    dst = os.path.join(TRASH, "reset-%s" % time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(dst, exist_ok=True)
    for f in files:
        shutil.move(os.path.join(SESS_DIR, f), os.path.join(dst, f))
    return len(files)


def main():
    ap = argparse.ArgumentParser(description="还原基本环境快照")
    ap.add_argument("--yes", action="store_true", help="真正执行（不加只预览）")
    ap.add_argument("--keep-sessions", action="store_true", help="保留现有会话，只重置数据库")
    ap.add_argument("--no-export", action="store_true", help="不重新导出 Excel")
    args = ap.parse_args()

    before = current_state()
    print("当前状态：")
    print("  行程 %d / 预订 %d / 变更 %d / 会话 %d  (Mongo %s)" % (
        before["trips"], before["bookings"], before["change_events"],
        before["sessions"], "在线" if before["online"] else "离线"))
    print("目标快照：行程 %d / 预订 %d / 变更 %d / 会话 %d" % (
        EXPECTED["trips"], EXPECTED["bookings"],
        EXPECTED["change_events"], EXPECTED["sessions"]))

    if not args.yes:
        print("\n这是预览。以下动作会被执行：")
        print("  1) 清空 travelPlan 与 travelPlan_eval")
        print("  2) 灌入 fixtures/seed_main.json")
        if args.keep_sessions:
            print("  3) 会话保持不变（--keep-sessions）")
        else:
            print("  3) 现有 %d 个会话归档到 .trash/reset-<时间>，然后重建 %d 个基准会话" % (
                before["sessions"], EXPECTED["sessions"]))
        print("  4) 校验并打印结果" + ("" if args.no_export else "，并重新导出 Excel"))
        print("\n确认执行请加 --yes")
        return 0

    print("\n开始还原…")

    # 1) 清库
    data = fixtures.load("seed_main")
    for dbname in ("travelPlan", fixtures.EVAL_DB):
        try:
            store = fixtures.open_store(dbname)
            removed = store.purge(drop_db=True)
            print("  清空 %-18s %s" % (dbname, removed or "（本来就空）"))
        except Exception as e:
            print("  清空 %s 失败：%s" % (dbname, e))

    # 2) 灌库
    store = fixtures.open_store("travelPlan")
    written = fixtures.apply(store, data)
    print("  灌入 travelPlan      %s" % written)

    # 3) 重建会话
    if not args.keep_sessions:
        n = archive_sessions()
        if n:
            print("  归档旧会话 %d 个" % n)
        rows = seed_sessions.build()
        print("  重建基准会话 %d 个" % len(rows))

    # 4) 校验
    after = current_state()
    print("\n还原结果：")
    ok = True
    for key in ("trips", "bookings", "change_events", "sessions"):
        if args.keep_sessions and key == "sessions":
            print("  %-14s %d（保留）" % (key, after[key]))
            continue
        good = after[key] == EXPECTED[key]
        ok = ok and good
        print("  %-14s %d  %s" % (key, after[key], "✓" if good else "✗ 期望 %d" % EXPECTED[key]))

    # 5) 导出
    if not args.no_export:
        try:
            import export_excel
            export_excel.main()
        except Exception as e:
            print("  导出 Excel 失败：%s" % e)

    print("\n%s" % ("快照已还原，可以开始手动验证。" if ok else "有条数不符，请检查上面的输出。"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())