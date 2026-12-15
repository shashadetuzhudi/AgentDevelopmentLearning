"""安全策略：一次工具调用该放行、该问、还是该拒。

判定顺序（先严后宽不重要，关键是**每一层都有明确理由**）：

    1. 级别         read 直接放行；write / effect 进入后续判定
    2. 工作区模式   readonly 拒绝写；workspace 只允许区内写；full 不限
    3. 预授权       effect 工具若在工作区配置的 preauth 名单里，且配额未满 → 自动放行
    4. 兜底         其余 write/effect 一律询问

预授权不是"关掉审批"，是**把逐次确认换成"策略 + 配额 + 审计"**：
它只对"用户事先声明允许"的那几个工具生效，且每次都会记账。
"""

import json
import os
import time

import tool_meta
from config import ROOT

STATE_DIR = os.path.join(ROOT, "state")
QUOTA_FILE = os.path.join(STATE_DIR, "preauth.json")
FAIL_FILE = os.path.join(STATE_DIR, "failures.json")
BREAKER_LIMIT = 3          # 连续失败几次后熔断

ALLOW, ASK, DENY = "allow", "ask", "deny"


# ── 配额账本 ────────────────────────────────────────────────

def _load_quota():
    try:
        with open(QUOTA_FILE, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_quota(data):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(QUOTA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def quota_used(workspace_name, tool, today=None):
    today = today or time.strftime("%Y-%m-%d")
    return int(_load_quota().get(today, {}).get("%s:%s" % (workspace_name, tool), 0))


def quota_add(workspace_name, tool):
    today = time.strftime("%Y-%m-%d")
    data = _load_quota()
    day = data.setdefault(today, {})
    key = "%s:%s" % (workspace_name, tool)
    day[key] = int(day.get(key, 0)) + 1
    _save_quota(data)
    return day[key]


# ── 熔断 ────────────────────────────────────────────────────

def _load_fail():
    try:
        with open(FAIL_FILE, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_fail(data):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(FAIL_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def note_result(tool, result):
    """成功清零、失败累加。返回连续失败次数。"""
    text = str(result)
    bad = ('"error"' in text) or ("失败" in text) or ("拒绝" in text)
    data = _load_fail()
    data[tool] = (int(data.get(tool) or 0) + 1) if bad else 0
    _save_fail(data)
    return data[tool]


def failures(tool):
    return int(_load_fail().get(tool) or 0)


def suspended(tool, limit=BREAKER_LIMIT):
    return failures(tool) >= limit


# ── 判定 ────────────────────────────────────────────────────

def decide(tool, args, ws, roots_for_write=None):
    """返回 (decision, reason)。decision ∈ {allow, ask, deny}。"""
    level = tool_meta.level(tool)
    if level == "read":
        return ALLOW, "只读工具"

    # 写类：先看工作区模式
    if level == "write":
        if ws["mode"] == "readonly":
            return DENY, "工作区 %s 为只读模式，不允许修改文件" % ws["name"]
        path = args.get("path")
        if ws["mode"] == "workspace" and path:
            import workspace
            target = path if os.path.isabs(path) else os.path.join(ws["path"], path)
            # 注意：file_tools 会把相对路径钉到项目根，这里按工作区根预判，
            # 最终仍由 file_tools 的沙箱做二次校验
            if not workspace.inside(target, roots_for_write or [ws["path"]]):
                return ASK, "目标路径在工作区之外（%s），需要确认" % path
        return ALLOW, "工作区内写入"

    # effect 类：先看熔断，再看预授权与配额
    if suspended(tool):
        return ASK, "连续失败 %d 次，已熔断，需要人工确认" % failures(tool)
    if tool in (ws.get("preauth") or []):
        limit = int(ws.get("quota_per_day") or 0)
        used = quota_used(ws["name"], tool)
        if limit and used >= limit:
            return ASK, "预授权次数已用完（%d/%d），需要人工确认" % (used, limit)
        return ALLOW, "预授权放行（今日第 %d 次%s）" % (
            used + 1, "/%d" % limit if limit else "")
    return ASK, "不可回滚操作，需要确认"


def commit(ws, tool, decision):
    """对已放行的 effect 记账。返回新的次数。"""
    if decision == ALLOW and tool_meta.level(tool) == "effect":
        return quota_add(ws["name"], tool)
    return quota_used(ws["name"], tool)


def audit_line(ws, tool, decision, reason):
    return "[策略] %s · %s · %s · %s" % (ws["name"], tool, decision, reason)