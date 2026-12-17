"""生成与夹具配套的**会话历史**（基本环境快照的一部分）。

为什么需要它：
    只有 trips 表没有会话，「跨会话记忆」就无从验证——recall 查的是会话原文。
    这批会话同时充当：
      1. 人工验证的素材（打开会话能看到当时的对话）
      2. recall / 质量用例的检索目标

约定：
    · 会话写进 sessions/main/，文件名即会话名
    · 每个会话的 summary 与 trips 里的关键事实一致
    · 内容简短（2~3 轮），但把关键数字说清楚，便于人工核对
"""

import io
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
SESSIONS = os.path.join(BASE, "sessions", "main")


def turn(question, answer):
    return [
        {"role": "user", "content": question},
        {"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": answer}]},
    ]


SESSIONS_DATA = [
    {
        "name": "2025-08-05_tokyo-trip",
        "updated": "2025-08-05 20:14:00",
        "summary": "东京 5 天双人游：机票 8,400、酒店 5,400，预算 45,000",
        "trip": "t_2025_trip_tyo",
        "turns": [turn(
            "8 月 10 号想去东京玩 5 天，两个人，帮我看看机票和酒店大概多少钱。",
            "查了下（模拟数据）：浦东—成田直飞 MU575，往返 2 人约 **¥8,400**；"
            "新宿的酒店 5 晚含早约 **¥5,400**。加上吃饭购物，建议按 **45,000** 备预算。")],
    },
    {
        "name": "2025-10-15_nyc-biz",
        "updated": "2025-10-15 09:22:00",
        "summary": "纽约出差改期：原定 10-27，客户推迟到 11-03，机酒约 19,800",
        "trip": "t_2025_biz_nyc",
        "turns": [
            turn("纽约出差原定 10 月 27 号那周，客户说推迟一周。",
                 "已按 **11-03 至 11-07** 重新安排：机票 CA981 往返 **¥11,800**，"
                 "曼哈顿中城酒店 5 晚 **¥8,000**，合计约 **¥19,800**。原日期已作废。"),
            turn("那就 11 月 3 号走吧。",
                 "好的，行程改为 **2025-11-03 ~ 2025-11-07**，其余不变。"),
        ],
    },
    {
        "name": "2025-11-15_iceland-cancel",
        "updated": "2025-11-15 21:03:00",
        "summary": "冰岛环岛行程取消（签证未出），原计划 11-20~11-28，预算 52,000",
        "trip": "t_2025_trip_isl",
        "turns": [turn(
            "冰岛那趟 11 月 20 号出发，签证还没下来，怎么办？",
            "签证没出的话建议取消这趟。原计划 **11-20 ~ 11-28**，预算 **52,000**，"
            "机票酒店都还没付全款，现在取消损失最小。要我标记为已取消吗？")],
    },
    {
        "name": "2026-07-05_tokyo-biz",
        "updated": "2026-07-05 14:05:00",
        "summary": "东京出差改期：原定 07-28，工厂检修推迟到 08-04，预算 16,800",
        "trip": "t_2026_biz_tyo",
        "turns": [turn(
            "下个月东京出差，7 月 28 号那周，客户说工厂要检修。",
            "那改到 **08-04 ~ 08-07** 吧。直飞往返约 **¥9,600**，酒店 3 晚约 **¥7,200**，"
            "合计预算 **16,800**。")],
    },
    {
        "name": "2026-09-10_munich",
        "updated": "2026-09-10 10:40:00",
        "summary": "慕尼黑出差 5 天，预算 19,400",
        "trip": "t_2026_biz_muc",
        "turns": [turn(
            "9 月慕尼黑出差 5 天，帮我算下要多少预算。",
            "往返机票约 **¥13,000**，酒店 4 晚约 **¥6,400**，合计 **19,400**（模拟数据）。")],
    },
    {
        "name": "2026-09-28_sapporo-cancel",
        "updated": "2026-09-28 19:30:00",
        "summary": "国庆札幌行程取消（家人行程冲突），原预算 31,000",
        "trip": "t_2026_trip_hkd",
        "turns": [turn(
            "国庆去札幌那趟，家里有事走不开了。",
            "理解。那趟原计划 **10-01 ~ 10-07**，预算 **31,000**，我把它标记为已取消。"
            "需要的话明年雪季再安排。")],
    },
    {
        "name": "2026-12-10_paris-2027",
        "updated": "2026-12-10 16:32:00",
        "summary": "2027 年 1 月巴黎出差：预算从 1.5 万上调到 2 万，酒店仍是候选",
        "trip": "t_2027_biz_par",
        "turns": [
            turn("明年 1 月要去巴黎出差，先按 1.5 万做预算。",
                 "好的，**2027-01-12 ~ 01-16**，先按 **15,000** 备。酒店我看几个候选。"),
            turn("客户又加了一天议程，预算提到 2 万吧。",
                 "已调整为 **20,000**。酒店候选：歌剧院附近那家 4 晚 **¥5,800**，"
                 "还**没下单**，也没付款。"),
        ],
    },
    {
        "name": "2026-12-12_kyoto-2027",
        "updated": "2026-12-12 11:08:00",
        "summary": "2027 年 4 月京都赏樱，两人，预算 30,000，酒店未定",
        "trip": "t_2027_trip_kyo",
        "turns": [turn(
            "明年 4 月想去京都看樱花，两个人。",
            "樱花季酒店很紧，建议尽早订。行程按 **2027-04-02 ~ 04-08**，"
            "预算先按 **30,000** 估。酒店还没定，要不要我先列几家候选？")],
    },
    {
        "name": "2026-11-20_biz-count",
        "updated": "2026-11-20 18:45:00",
        "summary": "查询今年出差次数：8 次，最近一次是武汉",
        "trip": None,
        "turns": [turn(
            "今年我出过几次差？",
            "按记录，2026 年出差 **8 次**：北京、上海（本地 2 次）、苏州、深圳、"
            "东京、慕尼黑、武汉。最近一次是 **11-10 武汉**。"
            "另有 1 次新加坡出差已取消。")],
    },
    {
        "name": "2025-12-28_year-review",
        "updated": "2025-12-28 22:10:00",
        "summary": "2025 年度回顾：旅行 4 次、出差 10 次，各取消 1 与 2 次",
        "trip": None,
        "turns": [turn(
            "帮我回顾一下今年出行。",
            "2025 年：旅行 **4 次**（上海本地、成都、东京、巴黎），出差 **10 次**"
            "（本地 2、国内 5、国外 3）。取消的有：冰岛旅行、首尔出差、西安出差。"
            "纽约那次从 10-27 改到 11-03，最终成行。")],
    },
]


def build():
    os.makedirs(SESSIONS, exist_ok=True)
    written = []
    for item in SESSIONS_DATA:
        items = []
        for pair in item["turns"]:
            items.extend(pair)
        doc = {
            "name": item["name"],
            "updated": item["updated"],
            "archived": False,
            "summary": item["summary"],
            "off_topic": 0,
            "items": items,
        }
        path = os.path.join(SESSIONS, item["name"] + ".json")
        with io.open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        written.append({"name": item["name"], "summary": item["summary"],
                        "trip": item["trip"], "turns": len(item["turns"]),
                        "updated": item["updated"]})
    return written


if __name__ == "__main__":
    rows = build()
    print("已生成会话 %d 个 → %s" % (len(rows), SESSIONS))
    for r in rows:
        print("  %-28s %d 轮  %s" % (r["name"], r["turns"], r["summary"][:36]))