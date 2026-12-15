"""本地文件与系统信息工具（沙箱在本项目目录内）。

设计原则：
  * 只允许访问项目根目录以内的路径（realpath 后比前缀），`..` 与符号链接失效
  * `config.ini` 与 `sessions/` 一律拒绝读写——前者含 key，后者是会话状态
  * 不提供通用 shell：命令的副作用不可枚举，分级模型会直接失效
  * 所有失败都返回字符串，不抛异常

每个工具返回 dict，交给上层 shaping 决定喂给模型多少。
"""

import os
import platform
import shutil
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 项目根目录

DENY_READ = {"config.ini", "config - 副本.ini"}
DENY_DIRS = ("sessions", "__pycache__", ".git")

MAX_READ_CHARS = 4000
MAX_WRITE_CHARS = 20000
MAX_LIST_ITEMS = 50


# ── 路径沙箱 ────────────────────────────────────────────────

# 允许读写的根目录；由入口按工作区模式注入（缺省只允许项目根）
CONTEXT = {"read_roots": [ROOT], "write_roots": [ROOT]}


def set_context(roots_read=None, roots_write=None):
    """入口按工作区模式注入允许的根。'*' 表示不限（full 模式）。"""
    if roots_read:
        CONTEXT["read_roots"] = list(roots_read)
    if roots_write is not None:
        CONTEXT["write_roots"] = list(roots_write)


def _inside(path, roots):
    if "*" in roots:
        return True
    real = os.path.realpath(path)
    for root in roots:
        base = os.path.realpath(root)
        if real == base or real.startswith(base + os.sep):
            return True
    return False


def resolve(raw, mode="read"):
    """把用户给的路径钉到允许的根以内。返回 (绝对路径, None) 或 (None, 错误说明)。"""
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        return None, "path 为空"
    path = os.path.realpath(os.path.join(ROOT, text))          # 相对路径按项目根解析
    roots = CONTEXT["write_roots"] if mode == "write" else CONTEXT["read_roots"]
    if not roots:
        return None, "当前工作区为只读模式，不允许写文件"
    if not _inside(path, roots):
        return None, "路径越界：超出当前工作区允许的范围"
    rel = os.path.relpath(path, ROOT)
    parts = rel.split(os.sep)
    if any(p in DENY_DIRS for p in parts):
        return None, "该目录不允许访问：%s" % rel
    if os.path.basename(path) in DENY_READ:
        return None, "该文件不允许访问（含凭据或状态）：%s" % rel
    return path, None


def _rel(path):
    return os.path.relpath(path, ROOT)


# ── 工具实现 ────────────────────────────────────────────────

def read_file(args):
    path, err = resolve(args.get("path"))
    if err:
        return {"error": err}
    if not os.path.isfile(path):
        return {"error": "文件不存在：%s" % _rel(path)}
    size = os.path.getsize(path)
    limit = min(int(args.get("max_chars") or MAX_READ_CHARS), MAX_READ_CHARS)
    with open(path, "rb") as f:
        raw = f.read(limit * 4)                       # 粗读，按字符再截
    try:
        text = raw.decode("utf-8", "replace")
    except Exception as e:
        return {"error": "解码失败：%s" % e}
    if "\x00" in text[:2000]:
        return {"error": "看起来是二进制文件，已拒绝"}
    return {
        "path": _rel(path),
        "bytes": size,
        "chars": len(text),
        "truncated": len(text) > limit,
        "content": text[:limit],
    }


def write_file(args):
    path, err = resolve(args.get("path"), "write")
    if err:
        return {"error": err}
    content = args.get("content")
    if not isinstance(content, str):
        return {"error": "content 必须是字符串"}
    if len(content) > MAX_WRITE_CHARS:
        return {"error": "内容过长（%d 字符），上限 %d" % (len(content), MAX_WRITE_CHARS)}
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    existed = os.path.exists(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return {"path": _rel(path), "overwrote": existed, "chars": len(content)}


def list_dir(args):
    path, err = resolve(args.get("path") or ".")
    if err:
        return {"error": err}
    if not os.path.isdir(path):
        return {"error": "目录不存在：%s" % _rel(path)}
    items = []
    for name in sorted(os.listdir(path)):
        full = os.path.join(path, name)
        try:
            st = os.stat(full)
        except OSError:
            continue
        items.append({
            "name": name,
            "is_dir": os.path.isdir(full),
            "bytes": st.st_size,
            "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
        })
    return {"path": _rel(path) or ".", "count": len(items),
            "entries": items[:MAX_LIST_ITEMS],
            "truncated": len(items) > MAX_LIST_ITEMS}


def system_info(args=None):
    """不通过 shell，直接用标准库取本机信息。"""
    usage = shutil.disk_usage(ROOT)
    return {
        "time": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "os": platform.platform(),
        "python": platform.python_version(),
        "cwd": os.getcwd(),
        "project_root": ROOT,
        "disk_free_gb": round(usage.free / 1024 ** 3, 1),
        "disk_total_gb": round(usage.total / 1024 ** 3, 1),
    }


FUNCS = {
    "read_file": read_file,
    "write_file": write_file,
    "list_dir": list_dir,
    "system_info": system_info,
}

TOOLS = [
    {
        "type": "function",
        "name": "read_file",
        "description": (
            "读取项目目录内的文本文件。返回文件大小、字符数与内容（默认前 4000 字符）。"
            "什么时候用：用户给出具体文件路径并要求查看内容，或需要确认某文件里写了什么。"
            "什么时候别用：只知道关键词不知道路径时用 search_docs；目录清单用 list_dir。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对项目根目录的路径，如 notes/a.md"},
                "max_chars": {"type": "integer", "description": "最多返回多少字符，默认 4000，上限 4000"},
            },
            "required": ["path"],
        },
    },
    {
        "type": "function",
        "name": "write_file",
        "description": (
            "在项目目录内写入文本文件（已存在则覆盖）。什么时候用：用户明确要求把结果保存成文件、"
            "写笔记、生成报告。什么时候别用：只做算术或查询时不要写文件。"
            "注意：sessions/ 与 config.ini 不允许写入。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对项目根目录的文件路径，如 notes/result.md"},
                "content": {"type": "string", "description": "要写入的完整文本"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "type": "function",
        "name": "list_dir",
        "description": (
            "列出项目目录内某个目录的条目（名称、是否目录、字节数、修改时间），最多 50 条。"
            "什么时候用：用户问某目录下有什么文件、或需要先看清结构再读文件。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对项目根目录的目录路径，默认 '.'"},
            },
            "required": [],
        },
    },
    {
        "type": "function",
        "name": "system_info",
        "description": (
            "获取本机基础信息：当前时间、操作系统、Python 版本、磁盘剩余、项目目录。"
            "什么时候用：用户问现在几点、机器配置、磁盘空间。什么时候别用：与计算或文件无关时。"
            "注意：本工具不执行任何系统命令。"
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
]