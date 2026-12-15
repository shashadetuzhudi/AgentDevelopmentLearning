"""终端渲染：宽度感知的表格、JSON 折叠、按需着色。

核心事实：**字符数 ≠ 显示宽度**。中文/全角占 2 列，英文占 1 列。
用 len() 对齐，中英混排必然错位。
"""

import json
import os
import shutil
import sys
import unicodedata

MIN_WIDTH = 40


def term_width(default=100):
    try:
        return max(MIN_WIDTH, shutil.get_terminal_size((default, 24)).columns)
    except OSError:
        return default


def color_on(stream=None):
    """重定向到文件时不着色（否则会把转义序列写进文件）。"""
    stream = stream or sys.stdout
    if not getattr(stream, "isatty", lambda: False)():
        return False
    return os.environ.get("NO_COLOR") is None


def paint(text, code):
    if not color_on():
        return text
    if os.name == "nt":
        try:
            os.system("")          # 打开 VT 处理
        except Exception:
            pass
    return "\033[%sm%s\033[0m" % (code, text)


def red(text):
    return paint(text, "31")


def yellow(text):
    return paint(text, "33")


def dim(text):
    return paint(text, "2")


def width(s):
    """显示宽度：全角/宽字符算 2。"""
    total = 0
    for ch in str(s):
        total += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return total


def pad(s, w, align="left"):
    s = str(s)
    gap = w - width(s)
    if gap <= 0:
        return s
    if align == "right":
        return " " * gap + s
    return s + " " * gap


def clip(s, w):
    """按显示宽度截断，超出加 …"""
    s = str(s)
    if width(s) <= w:
        return s
    out, used = [], 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + cw > w - 1:
            break
        out.append(ch)
        used += cw
    return "".join(out) + "…"


# ── 表格 ────────────────────────────────────────────────────

def is_table(lines):
    body = [l for l in lines if l.strip()]
    return len(body) >= 2 and body[0].strip().startswith("|") and set(
        body[1].strip().replace("|", "").replace(" ", "")) <= set("-:") and body[1].strip()


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def render_table(lines, max_width=None):
    """把 markdown 表格渲染成对齐的纯文本。"""
    max_width = max_width or term_width()
    rows = [_cells(l) for l in lines if l.strip() and not set(
        l.strip().replace("|", "").replace(" ", "")) <= set("-:")]
    if not rows:
        return []
    cols = max(len(r) for r in rows)
    rows = [r + [""] * (cols - len(r)) for r in rows]
    widths = [max(width(r[i]) for r in rows) for i in range(cols)]

    # 超宽：按比例压缩（至少 6 列宽）
    total = sum(widths) + 3 * (cols - 1)
    if total > max_width:
        overflow = total - max_width
        while overflow > 0:
            i = widths.index(max(widths))
            if widths[i] <= 6:
                break
            widths[i] -= 1
            overflow -= 1

    out = []
    for idx, r in enumerate(rows):
        line = " │ ".join(pad(clip(r[i], widths[i]), widths[i]) for i in range(cols))
        out.append(line)
        if idx == 0:
            out.append("─┼─".join("─" * w for w in widths))
    return out


def render_markdown(text, max_width=None):
    """把回答里的 markdown 表格渲染成对齐文本；其余行原样。"""
    max_width = max_width or term_width()
    lines = str(text).splitlines()
    out, i = [], 0
    while i < len(lines):
        if lines[i].strip().startswith("|"):
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i])
                i += 1
            out.extend(render_table(block, max_width) if is_table(block) else block)
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


# ── 工具结果 ────────────────────────────────────────────────

def render_result(result, max_lines=12, max_width=None):
    """工具结果：结构化 dict 展开成 key: value；过长折叠。"""
    max_width = max_width or term_width()
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return clip(result.replace("\n", " ⏎ "), max_width)
    if not isinstance(result, dict):
        return clip(str(result), max_width)

    lines = []
    for k, v in result.items():
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        lines.append("  %s: %s" % (k, clip(v, max_width - 12)))
        if len(lines) >= max_lines:
            lines.append(dim("  …（共 %d 个字段）" % len(result)))
            break
    return "\n".join(lines)


# ── 代码块与分页 ────────────────────────────────────────────

def render_code(lines):
    """把 ``` 代码块包成竖线框（不引入高亮依赖，只用暗色）。"""
    return [dim("  │ " + line) for line in lines]


def render_markdown_full(text, max_width=None):
    """在 render_markdown 基础上处理代码块与长表格。"""
    max_width = max_width or term_width()
    src = str(text).splitlines()
    out, i = [], 0
    while i < len(src):
        if src[i].strip().startswith("```"):
            lang = src[i].strip()[3:].strip()
            i += 1
            block = []
            while i < len(src) and not src[i].strip().startswith("```"):
                block.append(src[i])
                i += 1
            i += 1
            if lang:
                out.append(dim("  ┌─ %s" % lang))
            out.extend(render_code(block))
            out.append(dim("  └─"))
            continue
        out.append(src[i])
        i += 1
    return render_markdown("\n".join(out), max_width)


def paginate(text, page_lines=None, stream=None):
    """长输出分页：交互式终端按页停留，非交互一次打完。"""
    stream = stream or sys.stdout
    lines = str(text).splitlines()
    if not color_on(stream):
        print(text)
        return
    page = page_lines or max(10, shutil.get_terminal_size((100, 24)).lines - 3)
    for start in range(0, len(lines), page):
        print("\n".join(lines[start:start + page]))
        if start + page >= len(lines):
            break
        try:
            input(dim("  -- 回车继续，q 退出 --"))
        except (EOFError, KeyboardInterrupt):
            break


def show(text, max_width=None):
    """统一出口：渲染 + 超长分页。"""
    rendered = render_markdown_full(text, max_width)
    if rendered.count("\n") > max(10, shutil.get_terminal_size((100, 24)).lines - 3):
        paginate(rendered)
    else:
        print(rendered)
