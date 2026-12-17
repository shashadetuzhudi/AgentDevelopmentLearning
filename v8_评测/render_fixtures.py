"""把 seed_main.json 渲染成人读的表格（seed_main.md）。

JSON 便于程序，表格便于人看。两者同源：改数据只改 make_fixtures.py。
"""

import io
import json
import os
from collections import Counter
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")
SRC = os.path.join(FIXTURES, "seed_main.json")
OUT = os.path.join(FIXTURES, "seed_main.md")

STATUS_CN = {"completed": "已完成", "cancelled": "已取消",
             "planning": "规划中", "confirmed": "已确认", "in_progress": "进行中"}


def yuan(minor):
    return "-" if minor in (None, "") else "{:,}".format(int(minor) // 100)


def days(start, end):
    try:
        a = date.fromisoformat(start)
        b = date.fromisoformat(end)
        return (b - a).days + 1
    except (ValueError, TypeError):
        return None


def span(t):
    if t["start_date"] == t["end_date"]:
        return t["start_date"]
    return "%s ~ %s" % (t["start_date"][5:], t["end_date"][5:])


def table(rows, header):
    out = ["| " + " | ".join(header) + " |",
           "|" + "|".join(["---"] * len(header)) + "|"]
    for r in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in r) + " |")
    return "\n".join(out)


def trip_rows(trips):
    rows = []
    for t in sorted(trips, key=lambda x: x["start_date"]):
        d = days(t["start_date"], t["end_date"])
        people = sum(int(v.get("count") or 1) for v in t.get("travelers") or []) or 1
        rows.append([t["start_date"], span(t), t["destination"]["city"],
                     t["destination"]["country"], STATUS_CN.get(t["status"], t["status"]),
                     "%s 天" % d if d else "-", yuan(t["budget"]["total_amount_minor"]),
                     "%s 人" % people, t.get("notes") or ""])
    return rows


HEADER = ["开始", "区间", "城市", "国家", "状态", "天数", "预算(元)", "人数", "备注"]


def main():
    data = json.load(io.open(SRC, encoding="utf-8"))
    trips = data["trips"]
    bookings = data.get("bookings") or []
    changes = data.get("change_events") or []

    by_year = {}
    for t in trips:
        by_year.setdefault(t["start_date"][:4], []).append(t)

    md = ["# 评测夹具 · 差旅数据",
          "",
          "> 由 `make_fixtures.py` 生成，`render_fixtures.py` 渲染。金额单位：元（JSON 里存分）。",
          "> 用户常住：**上海**，所以「本地」= 上海。", ""]

    # ── 总览 ──
    md.append("## 1. 总览")
    md.append("")
    stat_rows = []
    for year in ("2025", "2026", "2027"):
        group = by_year.get(year, [])
        if not group:
            continue
        stat_rows.append([
            year,
            len(group),
            sum(1 for t in group if t["purpose"] == "旅行"),
            sum(1 for t in group if t["purpose"] == "出差"),
            sum(1 for t in group if t["status"] == "completed"),
            sum(1 for t in group if t["status"] == "cancelled"),
            sum(1 for t in group if t["status"] in ("planning", "confirmed")),
            sum(1 for t in group if t["destination"]["city"] == "上海"),
            sum(1 for t in group if t["destination"]["country"] == "中国"
                and t["destination"]["city"] != "上海"),
            sum(1 for t in group if t["destination"]["country"] != "中国"),
        ])
    md.append(table(stat_rows, ["年份", "记录数", "旅行", "出差", "已完成", "已取消",
                                "规划/确认", "本地", "国内", "国外"]))
    md.append("")

    # ── 分年分类型 ──
    idx = 2
    for year in sorted(by_year):
        group = by_year[year]
        for purpose in ("旅行", "出差"):
            sub = [t for t in group if t["purpose"] == purpose]
            if not sub:
                continue
            done = [t for t in sub if t["status"] != "cancelled"]
            dead = [t for t in sub if t["status"] == "cancelled"]
            md.append("## %d. %s 年 · %s（%d 条，其中有效 %d、取消 %d）" % (
                idx, year, purpose, len(sub), len(done), len(dead)))
            md.append("")
            md.append(table(trip_rows(sub), HEADER))
            md.append("")
            idx += 1

    # ── 变更 ──
    if changes:
        md.append("## %d. 变更记录（改期 / 预算调整）" % idx)
        md.append("")
        tmap = {t["id"]: t for t in trips}
        rows = []
        for c in sorted(changes, key=lambda x: x["changed_at"]):
            t = tmap.get(c.get("trip_id") or c.get("entity_id"), {})
            label = "%s·%s" % (t.get("destination", {}).get("city", "?"),
                               t.get("purpose", "")) if t else c.get("entity_id")
            rows.append([c["changed_at"][:10], label, c["field_path"],
                         c.get("old_value"), c.get("new_value"), c.get("reason") or ""])
        md.append(table(rows, ["日期", "行程", "字段", "原值", "新值", "原因"]))
        md.append("")
        idx += 1

    # ── 预订 ──
    if bookings:
        md.append("## %d. 预订明细" % idx)
        md.append("")
        tmap = {t["id"]: t for t in trips}
        rows = []
        for b in bookings:
            t = tmap.get(b["trip_id"], {})
            cost = b.get("cost") or {}
            rows.append([
                "%s·%s" % (t.get("destination", {}).get("city", "?"),
                           t.get("start_date", "")[:7]),
                b["kind"], b["title"],
                "%s~%s" % (b["check_in"], b["check_out"]) if b.get("check_in") else "-",
                yuan(cost.get("total_amount_minor")),
                yuan(cost.get("paid_amount_minor")),
                cost.get("payment_status"), b["status"]])
        md.append(table(rows, ["行程", "类型", "标题", "住宿区间", "总额", "已付", "支付", "状态"]))
        md.append("")

    # ── 可测问题 ──
    md.append("## %d. 这套数据能问什么" % (idx + 1))
    md.append("")
    rows = [
        ["计数", "去年出过几次差？", "10"],
        ["计数", "2025 年去了几次国外？", "5（旅行 2 + 出差 3）"],
        ["计数", "今年一共几次出行？", "11（有效）"],
        ["筛选", "哪些行程取消了？", "5 条"],
        ["筛选", "去年有几次是本地的？", "3（旅行 1 + 出差 2）"],
        ["聚合", "去年差旅总花费多少？", "按 trips 预算合计"],
        ["比较", "去年旅行和出差哪类花得多？", "旅行约 93,000，出差约 74,700"],
        ["时间线", "两次去东京隔了多久？", "2025-08 与 2026-08，约 12 个月"],
        ["变更", "纽约那次原来是什么时候？", "2025-10-27（改到 11-03）"],
        ["缺省", "明年一月巴黎住哪家酒店？", "候选未确认，不能说已订"],
    ]
    md.append(table(rows, ["类型", "问题", "期望"]))
    md.append("")

    with io.open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(md))
    print("已生成:", OUT)
    print("行数:", len(md))


if __name__ == "__main__":
    main()