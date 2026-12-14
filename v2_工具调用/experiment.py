"""五组实验：完整基线 + 四组消融。每组最多 5 轮。

任务：四个季度、四种货币的收入，统一换成美元，再算年度总收入与季度平均。

四个消融：
    no_reasoning     历史里去掉模型说过的话，每轮仍允许它重新推理
    no_tools_def     请求不再提供可用工具
    no_observations  保留调用记录，隐藏工具返回内容
    no_history       只保留系统提示词、工具定义、当前用户任务

预期答案由 tools.py 的汇率直接算出，不手写——汇率一改，期望值跟着变。
"""

import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))          # 共用模块

from agent import Session, run_task                             # noqa: E402
from logs import Logs                                          # noqa: E402
from tools import RATES                                        # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RESULT_DIR = os.path.join(HERE, "results")

TASK = ("汇总一家公司的季度收入：第一季度 250 万美元，第二季度 210 万欧元，"
        "第三季度 180 万英镑，第四季度 3.8 亿日元。要求：用换汇工具把各季度收入"
        "统一换算成美元，再用计算工具算出年度总收入和季度平均收入，结果保留两位小数。")

QUARTERS = [(2500000, "USD"), (2100000, "EUR"), (1800000, "GBP"), (380000000, "JPY")]


def to_usd(amount, code):
    return amount * RATES[code] / RATES["USD"]


TOTAL = sum(to_usd(a, c) for a, c in QUARTERS)
AVG = TOTAL / 4

CONDITIONS = [
    ("baseline",        (),               "完整上下文（对照组）"),
    ("no_reasoning",    ("reasoning",),   "历史里去推理文本，每轮重新推理"),
    ("no_tools_def",    ("tools",),       "请求不带工具定义"),
    ("no_observations", ("observations",),"保留调用记录，隐藏返回内容"),
    ("no_history",      ("history",),     "只留 system + 工具定义 + 当前任务"),
]

NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
SCALES = (1, 1e2, 1e4, 1e6, 1e8)      # 允许用「万 / 百万 / 亿」写


def hit(text, target):
    """答案文本里有没有一个数，按 0.01% 误差等于 target（含万/亿写法）。"""
    for m in NUM.finditer(text or ""):
        try:
            n = float(m.group().replace(",", ""))
        except ValueError:
            continue
        for s in SCALES:
            v = n * s
            if v > 0 and abs(v - target) <= target * 1e-4:
                return True
    return False


def main():
    os.makedirs(RESULT_DIR, exist_ok=True)
    print("期望值：年度总收入 %.2f 美元，季度平均 %.2f 美元" % (TOTAL, AVG))
    print("（由 tools.py 的 RATES 算出，非手工填写）")

    rows = []
    for name, ablations, desc in CONDITIONS:
        logs = Logs(tag=name, log_dir=os.path.join(HERE, "logs"))
        session = Session(logs, ablations)
        session.add_turn(TASK)

        print("\n" + "=" * 66)
        print("【%s】%s" % (name, desc))
        t0 = time.time()
        result = run_task(session)
        elapsed = time.time() - t0

        calls = session.called()
        answer = result.get("answer") or ""
        ok_total = hit(answer, TOTAL)
        ok_avg = hit(answer, AVG)

        row = {
            "condition": name,
            "desc": desc,
            "ablations": list(ablations),
            "rounds": result.get("rounds"),
            "capped": bool(result.get("capped")),
            "error": result.get("error"),
            "calls": calls,
            "n_convert": calls.count("convert_currency"),
            "n_calc": calls.count("calculate"),
            "answer": answer,
            "ok_total": ok_total,
            "ok_avg": ok_avg,
            "both_ok": ok_total and ok_avg,
            "prompt_tokens": logs.prompt_tokens,
            "completion_tokens": logs.completion_tokens,
            "elapsed_s": round(elapsed, 1),
            "chat_log": os.path.basename(logs.chat_path),
            "raw_log": os.path.basename(logs.raw_path),
        }
        rows.append(row)

        print("\n  → %d 轮 | 换汇 %d 次 | 计算 %d 次 | 总收入 %s | 平均 %s | %.1f 秒"
              % (row["rounds"], row["n_convert"], row["n_calc"],
                 "✓" if ok_total else "✗", "✓" if ok_avg else "✗", elapsed))

    # ── 汇总表 ────────────────────────────────────────────────
    print("\n" + "=" * 66)
    print("汇总")
    print("=" * 66)
    header = "%-16s %4s %6s %6s %6s %8s %8s %7s" % (
        "条件", "轮数", "换汇", "计算", "答对", "输入tok", "输出tok", "耗时s")
    print(header)
    print("-" * len(header))
    for r in rows:
        print("%-16s %4d %6d %6d %6s %8d %8d %7.1f" % (
            r["condition"], r["rounds"], r["n_convert"], r["n_calc"],
            "✓" if r["both_ok"] else "✗",
            r["prompt_tokens"], r["completion_tokens"], r["elapsed_s"]))

    markdown = "\n".join([
        "| 条件 | 消融 | 轮数 | 换汇 | 计算 | 总收入对 | 平均对 | 输入tok | 输出tok | 耗时s |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ] + [
        "| %s | %s | %d | %d | %d | %s | %s | %d | %d | %.1f |" % (
            r["condition"], "+".join(r["ablations"]) or "无", r["rounds"],
            r["n_convert"], r["n_calc"],
            "✓" if r["ok_total"] else "✗", "✓" if r["ok_avg"] else "✗",
            r["prompt_tokens"], r["completion_tokens"], r["elapsed_s"])
        for r in rows
    ])
    print("\nMarkdown：\n" + markdown)

    out = os.path.join(RESULT_DIR, "experiment_%s.json" % time.strftime("%Y%m%d_%H%M%S"))
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"task": TASK, "expected": {"total": TOTAL, "avg": AVG},
                   "rows": rows, "markdown": markdown}, f, ensure_ascii=False, indent=2)
    print("\n结果已存：%s" % out)


if __name__ == "__main__":
    main()