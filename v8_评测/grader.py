"""判定器：把「观测结果」变成「通过 / 失败 / 跳过」。

三类判定，按可靠性排序：

    规则断言（默认）   确定性，可进 CI
    包含匹配           用于"必须出现某句话"这类软断言
    模型裁判           仅在脚本里显式启用，且必须报裁判本身的准确率

设计原则：**判定逻辑与执行逻辑分离**——runner 只负责拿到 observation，
grader 只负责判断，这样换判定口径不需要改执行器。
"""

import json
import re

PASS, FAIL, SKIP = "pass", "fail", "skip"


def _last_answer(stdout):
    """多轮对话的 stdout 含全部轮次。判质量只看**最后一轮回答**，
    否则前面轮次里提到的行程会污染断言（"禁止出现巴黎"会被第 1 轮命中）。
    """
    text = str(stdout or "")
    idx = text.rfind("Qwen:")
    if idx < 0:
        return text
    tail = text[idx + len("Qwen:"):]
    # 截到本轮结束标记（tokens 行 / 下一轮提示之前）
    for marker in ("[tokens]", "\n你:"):
        pos = tail.find(marker)
        if pos > 0:
            tail = tail[:pos]
    return tail


def _norm(text):
    """归一化：去空格、千分位、全角括号，便于"关键点"匹配。"""
    text = str(text or "")
    for ch in (" ", "\u3000", ",", "，", "\n", "\t"):
        text = text.replace(ch, "")
    return text.lower()


def judge(case, observation):
    """返回 (verdict, detail)。observation 形如 {"ok": bool, "detail": ...}。"""
    kind = case.get("kind", "check")

    if observation.get("skipped"):
        return SKIP, {"reason": observation["skipped"]}

    if kind == "check":
        ok = bool(observation.get("ok"))
        expect = case.get("expect", True)
        return (PASS if ok == expect else FAIL), observation.get("detail") or {}

    if kind == "cli":
        rc = observation.get("returncode")
        out = observation.get("stdout") or ""
        if rc != case.get("expect_rc", 0):
            return FAIL, {"returncode": rc, "stdout_tail": out[-400:]}
        for needle in case.get("must_contain") or []:
            if needle not in out:
                return FAIL, {"missing_text": needle, "stdout_tail": out[-400:]}
        for needle in case.get("must_not_contain") or []:
            if needle in out:
                return FAIL, {"forbidden_text": needle}
        return PASS, {"returncode": rc}

    if kind == "quality":
        out = observation.get("stdout") or ""
        if observation.get("returncode") not in (0, None):
            return FAIL, {"returncode": observation.get("returncode"),
                          "stdout_tail": out[-400:]}

        points = case.get("expect_points") or []
        forbids = case.get("forbid_points") or []
        answer = _last_answer(out)
        text = _norm(answer)

        hit = [p for p in points if _norm(p) in text]
        bad = [p for p in forbids if _norm(p) in text]
        coverage = round(len(hit) / len(points), 2) if points else 0.0
        need = case.get("min_coverage", 0.8)

        detail = {"coverage": coverage, "hit": hit,
                  "miss": [p for p in points if p not in hit],
                  "forbidden_hits": bad,
                  "answer_head": answer.strip()[:120]}
        if bad:
            return FAIL, detail

        for name, pattern in (case.get("regex_none") or {}).items():
            if re.search(pattern, answer):
                detail["regex_none_hit"] = name
                return FAIL, detail
        return (PASS if coverage >= need else FAIL), detail

    if kind == "agent":
        out = observation.get("stdout") or ""
        if observation.get("returncode") not in (0, None):
            return FAIL, {"returncode": observation.get("returncode"), "stdout_tail": out[-400:]}
        for needle in case.get("must_contain") or []:
            if needle not in out:
                return FAIL, {"missing_text": needle, "stdout_tail": out[-600:]}
        for name, pattern in (case.get("regex_all") or {}).items():
            if not re.search(pattern, out):
                return FAIL, {"regex_miss": name, "pattern": pattern,
                              "stdout_tail": out[-600:]}
        for needle in case.get("must_not_contain") or []:
            if needle in out:
                return FAIL, {"forbidden_text": needle}
        for name, pattern in (case.get("regex_none") or {}).items():
            if re.search(pattern, out):
                return FAIL, {"regex_none_hit": name}
        return PASS, {"chars": len(out)}

    return FAIL, {"error": "未知用例类型：%s" % kind}


def summarize(results):
    """按 level 汇总通过率，并给出整体数字。"""
    total = len(results)
    passed = sum(1 for r in results if r["verdict"] == PASS)
    failed = sum(1 for r in results if r["verdict"] == FAIL)
    skipped = sum(1 for r in results if r["verdict"] == SKIP)

    by_level = {}
    for r in results:
        level = r.get("level") or "unknown"
        bucket = by_level.setdefault(level, {"pass": 0, "fail": 0, "skip": 0, "total": 0})
        bucket[r["verdict"]] = bucket.get(r["verdict"], 0) + 1
        bucket["total"] += 1

    for bucket in by_level.values():
        graded = bucket["total"] - bucket["skip"]
        bucket["rate"] = round(bucket["pass"] / graded, 4) if graded else None

    cov = [r["detail"]["coverage"] for r in results
           if r.get("kind") == "quality" and isinstance(r.get("detail"), dict)
           and "coverage" in r["detail"]]

    return {
        "avg_coverage": round(sum(cov) / len(cov), 3) if cov else None,
        "total": total, "pass": passed, "fail": failed, "skip": skipped,
        "graded": total - skipped,
        "rate": round(passed / (total - skipped), 4) if total - skipped else None,
        "by_level": by_level,
    }


def markdown(results, summary, fingerprint=None):
    """生成可贴进文档的报告。"""
    lines = ["| ID | 层级 | 用例 | 结果 | 说明 |", "|---|---|---|---|---|"]
    icon = {PASS: "✅", FAIL: "❌", SKIP: "⏭️"}
    for r in results:
        detail = r.get("detail") or {}
        note = ""
        if r["verdict"] == FAIL:
            note = json.dumps(detail, ensure_ascii=False)[:120]
        elif r["verdict"] == SKIP:
            note = detail.get("reason", "")
        lines.append("| %s | %s | %s | %s | %s |" % (
            r["id"], r.get("level"), r.get("name"), icon.get(r["verdict"], "?"), note))

    lines.append("")
    lines.append("**合计**：%d 条，通过 %d，失败 %d，跳过 %d，通过率 **%s**" % (
        summary["total"], summary["pass"], summary["fail"], summary["skip"],
        ("%.1f%%" % (summary["rate"] * 100)) if summary["rate"] is not None else "—"))
    if fingerprint:
        lines.append("")
        lines.append("版本指纹：" + " · ".join("%s=%s" % (k, v) for k, v in fingerprint.items()))
    return "\n".join(lines)