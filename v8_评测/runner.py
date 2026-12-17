"""执行器：读用例 → 执行 → 交给 grader → 出报告。

用法：
    python v8_评测\\runner.py                 # 只跑离线用例（不花钱）
    python v8_评测\\runner.py --online        # 连在线用例一起跑（会调模型）
    python v8_评测\\runner.py --id E05        # 单条
    python v8_评测\\runner.py --json out.json # 另存机器可读结果

设计要点：
    · 用例与执行分离：cases.jsonl 只描述「期望什么」，怎么跑由 kind 决定
    · 环境冻结：跑之前记录版本指纹（模块数、工具数、模型名、索引状态）
    · 失败不影响后续：单条异常记为 fail，不中断整轮
"""

import argparse
import io
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(BASE, "common"))

import checks
import grader

CASES = os.path.join(HERE, "cases.jsonl")
CHAT = os.path.join(BASE, "v7_长期记忆", "chat.py")


def load_cases(path=CASES):
    cases = []
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                cases.append(json.loads(line))
    return cases


def fingerprint():
    """记录本次评测的环境，缺了它数字不可比。"""
    fp = {"time": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        import tools
        fp["tools"] = len(tools.TOOLS)
    except Exception:
        fp["tools"] = "?"
    try:
        import config
        fp["model"] = config.MODEL
    except Exception:
        pass
    try:
        import tool_rag
        ok, _ = tool_rag.check_sync(__import__("tools").TOOLS)
        fp["index"] = "ok" if ok else "stale"
    except Exception:
        fp["index"] = "?"
    try:
        import travel_store
        st = travel_store.Store().status()
        fp["mongo"] = "online" if st["online"] else "offline"
    except Exception:
        fp["mongo"] = "?"
    return fp


def run_check(case):
    ok, detail = checks.run(case["check"])
    return {"ok": ok, "detail": detail}


def run_cli(case):
    """跑一条命令行，捕获输出。"""
    cmd = [sys.executable, "-u"] + case["argv"]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.update(case.get("env") or {})
    try:
        proc = subprocess.run(cmd, cwd=BASE, env=env, input="",
                              capture_output=True, text=True, timeout=case.get("timeout", 120))
        return {"returncode": proc.returncode,
                "stdout": proc.stdout + proc.stderr}
    except subprocess.TimeoutExpired:
        return {"returncode": -1, "stdout": "（超时）"}


def run_agent(case):
    """跑一次真实对话（一次性提问，结束即入库）。

    若用例带 setup，则：灌夹具进 travelPlan_eval → 用 MONGO_DB 覆盖指向它 →
    跑完清理。真实库不受影响。
    """
    env = {"PYTHONIOENCODING": "utf-8"}
    env.update(case.get("env") or {})

    if case.get("post_check"):
        checks.run("db_snapshot")          # 前置快照，供后置比对

    if case.get("setup"):
        import fixtures
        store = fixtures.open_store()
        fixtures.apply(store, fixtures.load(case["setup"]))
        env["MONGO_DB"] = fixtures.EVAL_DB
    session = case.get("session", "eval-%s" % case["id"])
    questions = case.get("questions") or [case.get("question")]
    questions = [q for q in questions if q]

    if len(questions) > 1:                     # 多轮：走交互模式，用管道喂输入
        argv = [sys.executable, "-u", CHAT, "--session", session]
        feed = "\n".join(questions + ["/exit"]) + "\n"
    else:
        argv = [sys.executable, "-u", CHAT, "--session", session, questions[0]]
        feed = ""

    full_env = dict(os.environ, **env)
    try:
        proc = subprocess.run(argv, cwd=BASE, env=full_env, input=feed,
                              capture_output=True, text=True,
                              timeout=case.get("timeout", 600))
        return {"returncode": proc.returncode,
                "stdout": proc.stdout + proc.stderr}
    except subprocess.TimeoutExpired:
        return {"returncode": -1, "stdout": "（超时）"}
    finally:
        if case.get("setup"):
            try:
                import fixtures
                fixtures.open_store().purge(drop_db=True)
            except Exception:
                pass


RUNNERS = {"check": run_check, "cli": run_cli,
           "agent": run_agent, "quality": run_agent}   # quality 与 agent 执行方式相同


def main():
    ap = argparse.ArgumentParser(description="Agent 评测执行器")
    ap.add_argument("--online", action="store_true", help="包含需要调用模型的用例")
    ap.add_argument("--id", help="只跑指定用例")
    ap.add_argument("--json", help="结果另存为 JSON")
    ap.add_argument("--md", help="报告另存为 Markdown")
    args = ap.parse_args()

    cases = load_cases()
    if args.id:
        cases = [c for c in cases if c["id"] == args.id]
    if not args.online:
        cases = [c for c in cases if c.get("kind") not in ("agent", "quality")]

    fp = fingerprint()
    print("评测开始 · %s" % fp["time"])
    print("环境：工具 %s · 模型 %s · 索引 %s · Mongo %s" % (
        fp.get("tools"), fp.get("model"), fp.get("index"), fp.get("mongo")))
    print("用例：%d 条%s\n" % (len(cases), "" if args.online else "（离线，未含在线用例）"))

    results = []
    for case in cases:
        runner = RUNNERS.get(case.get("kind", "check"))
        if not runner:
            results.append(dict(case, verdict=grader.FAIL,
                                detail={"error": "无执行器"}))
            continue
        started = time.time()
        try:
            observation = runner(case)
        except Exception as e:
            observation = {"ok": False, "detail": {"error": repr(e)}}
        # 后置检查：跑完模型后再验一次系统状态（如"库是否被改动"）
        if case.get("post_check"):
            p_ok, p_detail = checks.run(case["post_check"])
            observation["detail"] = {"output": (observation.get("detail") or {}),
                                     "post_check": p_detail}
            if not p_ok:
                observation["returncode"] = observation.get("returncode", 0)
                observation.setdefault("stdout", "")
                verdict, detail = grader.FAIL, {"post_check_failed": p_detail}
                results.append(dict(case, verdict=verdict, detail=detail,
                                    elapsed=round(time.time() - started, 2)))
                print("❌ %-5s %-28s %s" % (case["id"], case.get("name"), grader.FAIL))
                continue

        verdict, detail = grader.judge(case, observation)
        results.append(dict(case, verdict=verdict, detail=detail,
                            elapsed=round(time.time() - started, 2)))
        icon = {grader.PASS: "✅", grader.FAIL: "❌", grader.SKIP: "⏭️"}[verdict]
        print("%s %-5s %-28s %s" % (icon, case["id"], case.get("name"), verdict))

    summary = grader.summarize(results)
    md = grader.markdown(results, summary, fp)

    if summary.get("avg_coverage") is not None:
        print("质量用例平均覆盖率：%.0f%%" % (summary["avg_coverage"] * 100))

    print("\n" + "=" * 70)
    print("通过 %d / 失败 %d / 跳过 %d ，通过率 %s" % (
        summary["pass"], summary["fail"], summary["skip"],
        ("%.1f%%" % (summary["rate"] * 100)) if summary["rate"] is not None else "—"))
    for level, bucket in summary["by_level"].items():
        print("  %-10s %d/%d" % (level, bucket["pass"], bucket["total"] - bucket["skip"]))

    stamp = time.strftime("%Y%m%d-%H%M%S")
    md_path = args.md or os.path.join(HERE, "report", "report_%s.md" % stamp)
    os.makedirs(os.path.dirname(md_path), exist_ok=True)
    with io.open(md_path, "w", encoding="utf-8") as f:
        f.write("# 评测报告 %s\n\n" % fp["time"])
        f.write(md + "\n")
    print("\n报告：%s" % md_path)

    if args.json:
        with io.open(args.json, "w", encoding="utf-8") as f:
            json.dump({"fingerprint": fp, "summary": summary, "results": results},
                      f, ensure_ascii=False, indent=1)
        print("JSON：%s" % args.json)

    return 0 if summary["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())