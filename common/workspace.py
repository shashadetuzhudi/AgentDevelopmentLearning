"""工作区：把"能读写哪里"从代码里搬到配置里。

一个工作区 = 一个目录 + 一种权限模式 + 一份规范文件（agent.md）。

模式：
    readonly   只读，不允许改任何本地文件
    workspace  可写本工作区，区外只读；不可回滚操作仍需审批
    full       任意路径可写（风险自负，仅建议在受信环境用）
"""

import os

from config import DEFAULT_WORKSPACE, WORKSPACES

MODES = ("readonly", "workspace", "full")
RULES_MAX_CHARS = 4000


def names():
    return sorted(WORKSPACES)


def get(name=None):
    """取工作区；不存在时返回 None。"""
    key = name or DEFAULT_WORKSPACE
    return WORKSPACES.get(key)


def resolve(name=None):
    """取工作区并校验路径存在；返回 (workspace, error)。"""
    ws = get(name)
    if not ws:
        return None, "未配置的工作区：%s（可用：%s）" % (name or DEFAULT_WORKSPACE,
                                                   "、".join(names()) or "无")
    if ws["mode"] not in MODES:
        return None, "工作区 %s 的 mode 非法：%s（应为 %s）" % (ws["name"], ws["mode"], "/".join(MODES))
    if not os.path.isdir(ws["path"]):
        return None, "工作区 %s 的路径不存在：%s" % (ws["name"], ws["path"])
    return ws, None


def rules_text(ws, limit=RULES_MAX_CHARS):
    """读取工作区规范文件（agent.md）；没有就返回空串。"""
    rel = ws.get("rules") or "agent.md"
    path = rel if os.path.isabs(rel) else os.path.join(ws["path"], rel)
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit).strip()
    except OSError:
        return ""


def write_roots(ws):
    """该工作区允许写入的根目录列表。"""
    if ws["mode"] == "readonly":
        return []
    if ws["mode"] == "full":
        return ["*"]
    return [ws["path"]]


def read_roots(ws):
    """允许读取的根：项目根 + 工作区（full 模式不限）。"""
    from config import ROOT
    if ws["mode"] == "full":
        return ["*"]
    roots = [ROOT]
    if ws["path"] not in roots:
        roots.append(ws["path"])
    return roots


def inside(path, roots):
    """路径是否落在任一允许根内（realpath 后比前缀；'*' 表示不限）。"""
    if "*" in roots:
        return True
    real = os.path.realpath(path)
    for root in roots:
        base = os.path.realpath(root)
        if real == base or real.startswith(base + os.sep):
            return True
    return False


def describe(ws):
    return "%s（%s）· %s" % (ws["name"], ws["mode"], ws["path"])