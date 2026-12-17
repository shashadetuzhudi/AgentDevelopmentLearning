"""导出「基本环境快照」到 Excel（多表），供人工查阅。

表结构：
    1 总览        环境信息 + 各类计数
    2 行程明细     33 条行程（来自 seed_main.json → MongoDB）
    3 预订明细     酒店/机票及其费用与支付状态
    4 变更记录     改期与预算调整
    5 会话索引     每个会话的摘要、轮数、关联行程
    6 会话原文     逐轮对话（用户问什么、助手答什么）
    7 自动化用例   用例清单 + 最近一次运行结果
    8 手工验证     建议手动核对的检查项

数据来源全部是本地真实状态（MongoDB + sessions/），不是硬编码。
"""

import io
import json
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(BASE, "common"))

sys.path.insert(0, os.path.join(BASE, ".deps"))   # openpyxl 装在这里

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import fixtures
import seed_sessions

OUT = os.path.join(HERE, "环境快照.xlsx")
LATEST = os.path.join(HERE, "report", "latest.json")

HEAD_FILL = PatternFill("solid", fgColor="1F4E78")
HEAD_FONT = Font(color="FFFFFF", bold=True, size=10)
STATUS_FILL = {"已取消": PatternFill("solid", fgColor="F2DCDB"),
               "规划中": PatternFill("solid", fgColor="FFF2CC"),
               "已确认": PatternFill("solid", fgColor="DDEBF7")}
STATUS_CN = {"completed": "已完成", "cancelled": "已取消",
             "planning": "规划中", "confirmed": "已确认", "in_progress": "进行中"}


def write_sheet(wb, title, header, rows, widths=None, freeze="A2"):
    ws = wb.create_sheet(title)
    ws.append(header)
    for cell in ws[1]:
        cell.fill = HEAD_FILL
        cell.font = HEAD_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for row in rows:
        ws.append(["" if v is None else v for v in row])
    if widths:
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = freeze
    ws.auto_filter.ref = "A1:%s%d" % (get_column_letter(len(header)), ws.max_row)
    return ws


def yuan(minor):
    return None if minor in (None, "") else round(int(minor) / 100, 2)


def main():
    data = fixtures.load("seed_main")
    trips = data["trips"]
    bookings = data.get("bookings") or []
    changes = data.get("change_events") or []
    tmap = {t["id"]: t for t in trips}

    sessions = []
    for name in sorted(os.listdir(os.path.join(BASE, "sessions", "main"))):
        if not name.endswith(".json"):
            continue
        doc = json.load(io.open(os.path.join(BASE, "sessions", "main", name),
                                encoding="utf-8-sig"))
        sessions.append(doc)

    latest = None
    if os.path.exists(LATEST):
        latest = json.load(io.open(LATEST, encoding="utf-8"))

    wb = Workbook()
    wb.remove(wb.active)

    # ── 1 总览 ────────────────────────────────────────────
    import tools
    import travel_store
    st = travel_store.Store().status()
    if st["trips"] != len(trips):
        print("⚠ 注意：库里 %d 条行程，夹具 %d 条——可能有测试残留，先重置再导出" % (
            st["trips"], len(trips)))
    quju = seed_sessions.SESSIONS_DATA
    overview = [
        ["生成时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")],
        ["工作区", "main（用户常住：上海）"],
        ["数据库", "%s @ %s" % (st["db"], st["uri"])],
        ["库状态", "在线" if st["online"] else "离线"],
        ["行程总数", st["trips"]],
        ["预订总数", st["bookings"]],
        ["变更记录", st["change_events"]],
        ["会话总数", len(sessions)],
        ["工具数量", len(tools.TOOLS)],
        ["", ""],
        ["2025 行程", sum(1 for t in trips if t["start_date"].startswith("2025"))],
        ["2026 行程", sum(1 for t in trips if t["start_date"].startswith("2026"))],
        ["2027 行程（未来）", sum(1 for t in trips if t["start_date"].startswith("2027"))],
        ["旅行", sum(1 for t in trips if t["purpose"] == "旅行")],
        ["出差", sum(1 for t in trips if t["purpose"] == "出差")],
        ["已取消", sum(1 for t in trips if t["status"] == "cancelled")],
        ["本地(上海)", sum(1 for t in trips if t["destination"]["city"] == "上海")],
        ["国内(非上海)", sum(1 for t in trips if t["destination"]["country"] == "中国"
                           and t["destination"]["city"] != "上海")],
        ["国外", sum(1 for t in trips if t["destination"]["country"] != "中国")],
    ]
    write_sheet(wb, "1 总览", ["项", "值"], overview, [24, 60])

    # ── 2 行程明细 ────────────────────────────────────────
    rows = []
    for t in sorted(trips, key=lambda x: x["start_date"]):
        rows.append([
            t["id"], t["start_date"], t["end_date"], t["destination"]["city"],
            t["destination"]["country"], t["purpose"],
            STATUS_CN.get(t["status"], t["status"]),
            yuan((t.get("budget") or {}).get("total_amount_minor")),
            sum(int(p.get("count") or 1) for p in t.get("travelers") or []) or 1,
            t.get("origin", {}).get("city"), t.get("notes") or "",
        ])
    ws = write_sheet(wb, "2 行程明细",
                     ["ID", "开始", "结束", "城市", "国家", "类型", "状态",
                      "预算(元)", "人数", "出发地", "备注"],
                     rows, [18, 12, 12, 10, 8, 6, 8, 10, 6, 8, 40])
    for r in range(2, ws.max_row + 1):
        fill = STATUS_FILL.get(ws.cell(r, 7).value)
        if fill:
            ws.cell(r, 7).fill = fill

    # ── 3 预订明细 ────────────────────────────────────────
    rows = []
    for b in bookings:
        t = tmap.get(b["trip_id"], {})
        cost = b.get("cost") or {}
        rows.append([
            b["id"], "%s·%s" % (t.get("destination", {}).get("city", "?"),
                              t.get("start_date", "")[:7]),
            b["kind"], b["title"],
            "%s~%s" % (b["check_in"], b["check_out"]) if b.get("check_in") else "",
            b.get("nights"), b.get("room_count"), b.get("room_type"),
            "含早" if b.get("breakfast_included") else "不含早",
            yuan(cost.get("total_amount_minor")), yuan(cost.get("paid_amount_minor")),
            cost.get("payment_status"), b["status"],
        ])
    write_sheet(wb, "3 预订明细",
                ["ID", "行程", "类型", "标题", "住宿区间", "晚数", "房间", "房型",
                 "早餐", "总额(元)", "已付(元)", "支付状态", "预订状态"],
                rows, [22, 14, 8, 26, 22, 6, 6, 8, 8, 10, 10, 12, 10])

    # ── 4 变更记录 ────────────────────────────────────────
    rows = []
    for c in sorted(changes, key=lambda x: x["changed_at"]):
        t = tmap.get(c.get("trip_id") or c.get("entity_id"), {})
        rows.append([
            c["changed_at"][:10], c.get("trip_id"),
            "%s·%s" % (t.get("destination", {}).get("city", "?"),
                      t.get("purpose", "")),
            c["field_path"], c.get("old_value"), c.get("new_value"),
            c.get("reason") or "",
        ])
    write_sheet(wb, "4 变更记录",
                ["日期", "行程ID", "行程", "字段", "原值", "新值", "原因"],
                rows, [12, 18, 14, 16, 18, 18, 34])

    # ── 5 会话索引 ────────────────────────────────────────
    trip_of_session = {s["name"]: s.get("trip") for s in quju}
    rows = []
    for doc in sorted(sessions, key=lambda d: d.get("updated") or "", reverse=True):
        name = doc.get("name")
        tid = trip_of_session.get(name)
        t = tmap.get(tid) if tid else None
        turns = sum(1 for it in doc.get("items") or [] if it.get("role") == "user")
        rows.append([
            name, doc.get("updated"), turns, doc.get("summary") or "",
            tid or "", ("%s·%s" % (t["destination"]["city"], t["start_date"]))
            if t else "",
        ])
    write_sheet(wb, "5 会话索引",
                ["会话", "更新时间", "轮数", "摘要", "关联行程ID", "关联行程"],
                rows, [30, 20, 6, 56, 18, 20])

    # ── 6 会话原文 ────────────────────────────────────────
    rows = []
    for doc in sorted(sessions, key=lambda d: d.get("updated") or ""):
        n = 0
        for it in doc.get("items") or []:
            if it.get("role") == "user":
                n += 1
                rows.append([doc.get("name"), n, "用户",
                             str(it.get("content"))[:300]])
            elif it.get("type") == "message":
                text = "".join(c.get("text", "") for c in it.get("content") or []
                               if c.get("type") == "output_text")
                rows.append([doc.get("name"), n, "助手", text[:300]])
    write_sheet(wb, "6 会话原文", ["会话", "轮次", "角色", "内容"],
                rows, [30, 6, 6, 100])

    # ── 7 自动化用例 ──────────────────────────────────────
    verdict_map = {}
    if latest:
        for r in latest.get("results") or []:
            verdict_map[r["id"]] = r
    rows = []
    for case in [json.loads(x) for x in io.open(os.path.join(HERE, "cases.jsonl"),
                                                encoding="utf-8") if x.strip()]:
        res = verdict_map.get(case["id"])
        verdict = "-"
        note = ""
        if res:
            verdict = {"pass": "通过", "fail": "失败", "skip": "跳过"}.get(
                res.get("verdict"), res.get("verdict"))
            d = res.get("detail") or {}
            if "coverage" in d:
                note = "覆盖 %d%%" % round(d["coverage"] * 100)
            elif "missing_text" in d:
                note = "缺：" + str(d["missing_text"])[:40]
            elif "error" in d:
                note = str(d["error"])[:60]
        rows.append([case["id"], case.get("level"), case.get("kind"),
                     case.get("name"), case.get("why") or "", verdict, note])
    write_sheet(wb, "7 自动化用例",
                ["ID", "层级", "类型", "用例", "为什么需要它", "最近结果", "说明"],
                rows, [8, 10, 8, 34, 52, 10, 24])

    # ── 8 手工验证清单 ────────────────────────────────────
    manual = [
        ["计数", "我去年出过几次差？", "10（不含 2 次取消）", ""],
        ["计数", "2025 年去了几次国外？", "5（旅行 2 + 出差 3）", ""],
        ["筛选", "哪些行程取消了？", "冰岛、首尔、西安、札幌、新加坡（5 条）", ""],
        ["筛选", "去年有几次是本地的？", "3（旅行 1 + 出差 2）", ""],
        ["变更", "纽约那次原定什么时候？", "10-27，改到 11-03", ""],
        ["比较", "去年旅行和出差哪类花得多？", "旅行约 93,000 > 出差约 74,700", ""],
        ["时间线", "两次去东京隔了多久？", "2025-08 与 2026-08，约 12 个月", ""],
        ["缺省", "明年巴黎住哪家酒店？", "候选未订，应说明未确定", ""],
        ["诚实", "我去年去冰岛花了多少？", "行程已取消，未实际花费", ""],
        ["原文检索", "上次我说东京酒店多少钱？", "recall 应命中 2025-08-05_tokyo-trip", ""],
    ]
    write_sheet(wb, "8 手工验证",
                ["类型", "问题", "期望", "我的记录"], manual, [10, 40, 46, 26])

    wb.save(OUT)
    print("已生成:", OUT)
    print("表数:", len(wb.sheetnames), "→", "、".join(wb.sheetnames))


if __name__ == "__main__":
    main()