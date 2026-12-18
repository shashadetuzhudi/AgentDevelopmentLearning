"""上下文投影与压缩。

铁律：**磁盘上的 items 只追加，永不写回压缩结果**。
本模块只负责"这一轮该发什么"（投影），不负责存盘。

三种手段，按代价从低到高：
    S2  丢弃 reasoning item      —— 无配对要求、无事实损失，免费
    S3  保留最近 N 个完整轮次      —— 切点必须落在轮次边界，不能切开调用/回传配对
    S8  更早的轮次并入滚动摘要    —— 需要一次模型调用，结果缓存进会话 meta

token 估算口径（`estimate_tokens` / `estimate_request`）：
    中文        0.7 token / 字
    英文词      1.3 token / 词
    其余 ASCII  0.35 token / 字符（JSON 括号、引号、标点）
    每条 item   额外 4 token（role/type 等结构开销）
最后乘 calibration 提供的校准系数。
"""

import json
import re
import clock
import time

CJK = re.compile(r"[\u4e00-\u9fff]")
WORD = re.compile(r"[A-Za-z0-9_]+")


def estimate_tokens(items, factor=1.0):
    """估 token：把每条 item **整体序列化**后再数。

    只数 content 会漏掉 function_call 的 arguments 与 *_output 的 output——
    工具返回值往往比正文还大，漏掉它们会让估算只有真实值的一半。
    """
    if isinstance(items, str):
        text, count = items, 1
    else:
        parts = []
        for it in items or []:
            parts.append(it if isinstance(it, str) else json.dumps(it, ensure_ascii=False))
        text, count = "\n".join(parts), len(items or [])

    cjk = len(CJK.findall(text))
    words = WORD.findall(text)
    ascii_rest = max(0, len(text) - cjk - sum(len(w) for w in words))
    est = cjk * 0.7 + len(words) * 1.3 + ascii_rest * 0.35 + count * 4
    return int(est * factor)


def estimate_request(payload, tools, instructions, factor=1.0):
    """整次请求的输入估算：消息 + 工具声明 + 系统指令。

    工具声明常占 2~4k token，漏了它会让估算偏小一半，校准系数被顶到上限。
    """
    base = estimate_tokens(payload, factor)
    tool_chars = len(json.dumps(tools, ensure_ascii=False)) if tools else 0
    instr_chars = len(instructions or "")
    return base + int((tool_chars + instr_chars) / 2.2)


def turn_bounds(items):
    """返回每个轮次的起始下标：轮次以 role=user 的消息开头。"""
    return [i for i, it in enumerate(items) if it.get("role") == "user"]


def split_old_recent(items, keep_turns):
    """按轮次切分：返回 (旧片段, 保留片段, 切点下标)。

    切点必须落在某个 user 消息上，保证 function_call 与其 output 不被拆开。
    """
    bounds = turn_bounds(items)
    if len(bounds) <= keep_turns:
        return [], items, len(items)
    cut = bounds[len(bounds) - keep_turns]
    return items[:cut], items[cut:], cut


def build_view(items, keep_turns, summary=None, preamble=None):
    """构造本次请求的 input：丢弃 reasoning + 保留最近 N 轮 + 前插摘要与前言。

    preamble 是"每轮都可能变"的上下文（如当前关注对象）。它必须放这里（user 消息），
    不能放 instructions——instructions 是稳定前缀，改动会破坏 prompt 缓存。
    """
    recent_src = items
    if summary:
        _, recent_src, _ = split_old_recent(items, keep_turns)
    view = []
    for text in (preamble or []):
        if text and str(text).strip():
            view.append({"role": "user", "content": str(text).strip()})
    if summary:
        view.append({"role": "user",
                     "content": "【此前对话摘要，供参考】\n" + summary.strip()})
    for item in recent_src:
        if item.get("type") == "reasoning":          # S2：推理项可丢
            continue
        view.append(item)
    return view


def digest(items):
    """无模型时的兜底摘要：取每轮用户提问的首句。"""
    lines = []
    for item in items:
        if item.get("role") == "user":
            text = str(item.get("content") or "").replace("\n", " ").strip()
            if text:
                lines.append("- " + text[:60])
    return "\n".join(lines[-20:]) or "(无历史)"


def should_compress(meta, limit_tokens, ratio):
    """是否需要（且允许）压缩：达到阈值 + 上一次活动不是今天。"""
    count = int(meta.get("last_input_tokens") or meta.get("context_tokens") or 0)
    if not count:
        return False, count, "无 token 记录"
    if count < limit_tokens * ratio:
        return False, count, "未达 %.0f%%（%d/%d）" % (ratio * 100, count, limit_tokens)
    updated = str(meta.get("updated") or "")
    if updated[:10] == clock.today():
        return False, count, "今天仍在会话中，留到下次"
    return True, count, "达阈值且已跨天"