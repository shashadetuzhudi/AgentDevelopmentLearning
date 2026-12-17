"""生成评测夹具：seed_main.json（机器读）+ seed_main.md（人读表格）。

数据规模（按需求设定）：

    2025 年   旅行 4 次（本地 1 / 国内 1 / 国外 2）
              出差 10 次（本地 2 / 国内 5 / 国外 3）
              取消：旅行 1 次、出差 2 次
              调整：1 次出差改期后成行
    2026 年   旅行 3 次（本地 1 / 国内 1 / 国外 1）+ 取消旅行 1 次
              出差 8 次（本地 2 / 国内 4 / 国外 2）+ 取消出差 1 次
              调整：1 次出差改期后成行
    2027 年   未来规划 3 次（出差 2 / 旅行 1）

金额一律存"分"（CNY）。日期固定，配合 EVAL_NOW 使用。
"""

import io
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")
HOME_CITY = "上海"
NOW = "2026-12-17T10:00:00"

# (id, 用途, 城市, 国家, 出发, 开始, 结束, 状态, 预算元, 人数, 备注)
ROWS = [
    # ── 2025 旅行 ──────────────────────────────────────
    ("t_2025_trip_local",  "旅行", "上海", "中国", HOME_CITY, "2025-03-08", "2025-03-09", "completed",  2000, 1, "本地佘山周末，不住店"),
    ("t_2025_trip_cd",     "旅行", "成都", "中国", HOME_CITY, "2025-05-01", "2025-05-04", "completed",  8000, 2, "五一，宽窄巷子+熊猫基地"),
    ("t_2025_trip_tyo",    "旅行", "东京", "日本", HOME_CITY, "2025-08-10", "2025-08-15", "completed", 45000, 2, "含购物，住新宿"),
    ("t_2025_trip_par",    "旅行", "巴黎", "法国", HOME_CITY, "2025-10-02", "2025-10-06", "completed", 38000, 1, "国庆"),
    ("t_2025_trip_isl",    "旅行", "雷克雅未克", "冰岛", HOME_CITY, "2025-11-20", "2025-11-28", "cancelled", 52000, 2, "计划已生成，因签证未出取消"),

    # ── 2025 出差（10 次）────────────────────────────
    ("t_2025_biz_bj",      "出差", "北京", "中国", HOME_CITY, "2025-01-14", "2025-01-16", "completed", 4200, 1, "季度评审"),
    ("t_2025_biz_sz",      "出差", "深圳", "中国", HOME_CITY, "2025-02-18", "2025-02-20", "completed", 3900, 1, "供应商对接"),
    ("t_2025_biz_shim",    "出差", "上海", "中国", HOME_CITY, "2025-03-25", "2025-03-25", "completed",    0, 1, "本地客户会议，无住宿"),
    ("t_2025_biz_hz",      "出差", "杭州", "中国", HOME_CITY, "2025-04-09", "2025-04-10", "completed", 2100, 1, "项目启动会"),
    ("t_2025_biz_sin",     "出差", "新加坡", "新加坡", HOME_CITY, "2025-06-03", "2025-06-06", "completed", 12800, 1, "海外客户拜访"),
    ("t_2025_biz_gz",      "出差", "广州", "中国", HOME_CITY, "2025-07-15", "2025-07-17", "completed", 3600, 1, "展会"),
    ("t_2025_biz_shexpo",  "出差", "上海", "中国", HOME_CITY, "2025-08-21", "2025-08-21", "completed",    0, 1, "本地展会，当日往返"),
    ("t_2025_biz_fra",     "出差", "法兰克福", "德国", HOME_CITY, "2025-09-08", "2025-09-12", "completed", 18600, 1, "海外展会"),
    ("t_2025_biz_nyc",     "出差", "纽约", "美国", HOME_CITY, "2025-11-03", "2025-11-07", "completed", 21500, 1, "原定 10-27，客户改期后成行"),
    ("t_2025_biz_cd2",     "出差", "成都", "中国", HOME_CITY, "2025-12-09", "2025-12-11", "completed", 3400, 1, "年终复盘"),

    # ── 2025 取消的出差（2 次）──────────────────────
    ("t_2025_biz_sel_cx",  "出差", "首尔", "韩国", HOME_CITY, "2025-06-24", "2025-06-26", "cancelled", 9800, 1, "客户临时取消会议"),
    ("t_2025_biz_xa_cx",   "出差", "西安", "中国", HOME_CITY, "2025-09-23", "2025-09-24", "cancelled", 2600, 1, "项目延期，计划作废"),

    # ── 2026 旅行 ──────────────────────────────────────
    ("t_2026_trip_local",  "旅行", "上海", "中国", HOME_CITY, "2026-02-14", "2026-02-15", "completed", 1800, 2, "本地亲子乐园"),
    ("t_2026_trip_xa",     "旅行", "西安", "中国", HOME_CITY, "2026-04-04", "2026-04-06", "completed", 6200, 2, "清明"),
    ("t_2026_trip_sel",    "旅行", "首尔", "韩国", HOME_CITY, "2026-07-20", "2026-07-24", "completed", 26000, 2, "暑期"),
    ("t_2026_trip_hkd",    "旅行", "札幌", "日本", HOME_CITY, "2026-10-01", "2026-10-07", "cancelled", 31000, 2, "国庆，因家人行程冲突取消"),

    # ── 2026 出差（8 次）────────────────────────────
    ("t_2026_biz_bj",      "出差", "北京", "中国", HOME_CITY, "2026-01-20", "2026-01-22", "completed", 4300, 1, "年度规划会"),
    ("t_2026_biz_shim",    "出差", "上海", "中国", HOME_CITY, "2026-02-26", "2026-02-26", "completed",    0, 1, "本地客户拜访"),
    ("t_2026_biz_sz2",     "出差", "苏州", "中国", HOME_CITY, "2026-03-18", "2026-03-19", "completed", 2200, 1, "工厂审核"),
    ("t_2026_biz_sz3",     "出差", "深圳", "中国", HOME_CITY, "2026-05-12", "2026-05-14", "completed", 4100, 1, "产品发布会"),
    ("t_2026_biz_shexpo2", "出差", "上海", "中国", HOME_CITY, "2026-06-11", "2026-06-11", "completed",    0, 1, "本地行业论坛"),
    ("t_2026_biz_tyo",     "出差", "东京", "日本", HOME_CITY, "2026-08-04", "2026-08-07", "completed", 16800, 1, "原定 07-28，改期后成行"),
    ("t_2026_biz_muc",     "出差", "慕尼黑", "德国", HOME_CITY, "2026-09-15", "2026-09-19", "completed", 19400, 1, "海外客户年度会谈"),
    ("t_2026_biz_wh",      "出差", "武汉", "中国", HOME_CITY, "2026-11-10", "2026-11-12", "completed", 3300, 1, "分公司巡检"),

    # ── 2026 取消的出差（1 次）──────────────────────
    ("t_2026_biz_sin_cx",  "出差", "新加坡", "新加坡", HOME_CITY, "2026-06-17", "2026-06-19", "cancelled", 11200, 1, "预算冻结，行程取消"),

    # ── 2027 未来规划 ────────────────────────────────
    ("t_2027_biz_par",     "出差", "巴黎", "法国", HOME_CITY, "2027-01-12", "2027-01-16", "planning", 20000, 1, "已提预算，待批"),
    ("t_2027_trip_kyo",    "旅行", "京都", "日本", HOME_CITY, "2027-04-02", "2027-04-08", "planning", 30000, 2, "樱花季，酒店未定"),
    ("t_2027_biz_nyc",     "出差", "纽约", "美国", HOME_CITY, "2027-03-09", "2027-03-13", "confirmed", 23000, 1, "机票已出，酒店待订"),
]

BOOKINGS = [
    # 东京 2025 旅行
    ("b_2025_tyo_hotel", "t_2025_trip_tyo", "lodging", "新宿华盛顿酒店", "candidate",
     "2025-08-10", "2025-08-15", 5, 1, 2, "大床房", True, 900, 5400, 5400, "paid", "ordered"),
    ("b_2025_tyo_flt", "t_2025_trip_tyo", "flight", "MU575 浦东-成田", "candidate",
     None, None, None, None, 2, None, None, 2100, 8400, 8400, "paid", "ordered"),
    # 纽约 2025 出差
    ("b_2025_nyc_flt", "t_2025_biz_nyc", "flight", "CA981 浦东-纽约", "candidate",
     None, None, None, None, 1, None, None, 11800, 11800, 11800, "paid", "ordered"),
    ("b_2025_nyc_hotel", "t_2025_biz_nyc", "lodging", "曼哈顿中城酒店", "candidate",
     "2025-11-03", "2025-11-08", 5, 1, 1, "标准间", True, 1600, 8000, 8000, "paid", "ordered"),
    # 巴黎 2027 未来（候选）
    ("b_2027_par_hotel", "t_2027_biz_par", "lodging", "巴黎歌剧院附近酒店", "candidate",
     "2027-01-12", "2027-01-16", 4, 1, 1, "标准间", None, 1450, 5800, 0, "unpaid", "chosen"),
]

CHANGES = [
    # 纽约 2025：改期
    ("c_nyc_date", "t_2025_biz_nyc", "start_date", "2025-10-27", "2025-11-03",
     "客户要求推迟一周", "2025-10-15T09:20:00"),
    ("c_nyc_end", "t_2025_biz_nyc", "end_date", "2025-10-31", "2025-11-07",
     "随开始日期顺延", "2025-10-15T09:20:00"),
    # 东京 2026：改期
    ("c_tyo_date", "t_2026_biz_tyo", "start_date", "2026-07-28", "2026-08-04",
     "客户工厂检修，推迟一周", "2026-07-05T14:02:00"),
    # 巴黎 2027：预算上调
    ("c_par_budget", "t_2027_biz_par", "budget", "1500000", "2000000",
     "客户增加一天议程", "2026-12-10T16:30:00"),
]


def to_minor(yuan):
    return int(round(float(yuan) * 100))


def build():
    trips = []
    for (tid, purpose, city, country, origin, start, end, status,
         budget, people, note) in ROWS:
        trips.append({
            "id": tid,
            "workspace": "main",
            "title": "%s·%s（%s）" % (city, purpose, start[:7]),
            "destination": {"city": city, "country": country},
            "origin": {"city": origin},
            "start_date": start,
            "end_date": end,
            "timezone": "Asia/Shanghai",
            "purpose": purpose,
            "status": status,
            "budget": {
                "currency": "CNY", "unit_amount_minor": None, "unit_basis": "total",
                "quantity": None, "total_amount_minor": to_minor(budget),
                "paid_amount_minor": to_minor(budget) if status == "completed" else 0,
                "payment_status": "paid" if status == "completed" else "unpaid",
                "includes_tax": None, "derived": False,
            },
            "travelers": [{"name": "本人", "relation": "self", "count": 1}]
                         + ([{"name": "同行人", "relation": "other", "count": people - 1}]
                            if people > 1 else []),
            "assumptions": [],
            "dedupe_key": "%s|%s" % (city, start),
            "merged_from": [],
            "source": {"session_id": "fixture", "message_ids": [], "quote": "",
                       "asserted_by": "user", "asserted_at": NOW},
            "notes": note,
            "created_at": NOW, "updated_at": NOW, "revision": 1,
        })

    bookings = []
    for (bid, tid, kind, title, _st, ci, co, nights, rooms, guests, room_type,
         breakfast, unit, total, paid, pay_status, status) in BOOKINGS:
        bookings.append({
            "id": bid, "trip_id": tid, "workspace": "main", "kind": kind,
            "title": title, "status": status,
            "city": None, "check_in": ci, "check_out": co, "nights": nights,
            "room_count": rooms, "guest_count": guests, "room_type": room_type,
            "breakfast_included": breakfast,
            "cost": {
                "currency": "CNY",
                "unit_amount_minor": to_minor(unit) if unit else None,
                "unit_basis": "room_night" if kind == "lodging" else "person_trip",
                "quantity": None,
                "total_amount_minor": to_minor(total),
                "paid_amount_minor": to_minor(paid),
                "payment_status": pay_status, "includes_tax": None, "derived": False,
            },
            "supplier_confirmation": None, "source": {"session_id": "fixture",
                                                      "quote": "", "asserted_by": "user"},
            "created_at": NOW, "updated_at": NOW, "revision": 1,
        })

    changes = []
    for (cid, tid, path, old, new, reason, at) in CHANGES:
        changes.append({
            "id": cid, "entity_type": "trip", "entity_id": tid, "trip_id": tid,
            "field_path": path, "old_value": old, "new_value": new,
            "reason": reason, "changed_at": at,
            "source": {"session_id": "fixture", "quote": reason,
                       "asserted_by": "user", "asserted_at": at},
        })

    return {"schema": "eval-fixture/1", "generated_at": NOW,
            "note": "评测夹具：33 条行程 + 5 条预订 + 4 条变更。金额单位=分。",
            "trips": trips, "bookings": bookings, "open_questions": [],
            "change_events": changes}


def stats(data):
    trips = data["trips"]
    def count(**kw):
        return sum(1 for t in trips
                   if all(t.get(k) == v or (k == "year" and t["start_date"][:4] == v)
                          for k, v in kw.items()))
    return {
        "总计": len(trips),
        "2025": sum(1 for t in trips if t["start_date"].startswith("2025")),
        "2026": sum(1 for t in trips if t["start_date"].startswith("2026")),
        "2027": sum(1 for t in trips if t["start_date"].startswith("2027")),
        "旅行": sum(1 for t in trips if t["purpose"] == "旅行"),
        "出差": sum(1 for t in trips if t["purpose"] == "出差"),
        "已完成": sum(1 for t in trips if t["status"] == "completed"),
        "已取消": sum(1 for t in trips if t["status"] == "cancelled"),
        "规划中": sum(1 for t in trips if t["status"] in ("planning", "confirmed")),
        "本地(上海)": sum(1 for t in trips if t["destination"]["city"] == HOME_CITY),
        "国内(非上海)": sum(1 for t in trips if t["destination"]["country"] == "中国"
                          and t["destination"]["city"] != HOME_CITY),
        "国外": sum(1 for t in trips if t["destination"]["country"] != "中国"),
    }


if __name__ == "__main__":
    os.makedirs(FIXTURES, exist_ok=True)
    data = build()
    path = os.path.join(FIXTURES, "seed_main.json")
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("已生成:", path)
    print("统计:", stats(data))