"""上下文投影与压缩。

铁律：**磁盘上的 items 只追加，永不写回压缩结果**。
本模块只负责"这一轮该发什么"（投影），不负责存盘。

三种手段，按代价从低到高：
    S2  丢弃 reasoning item      —— 无配对要求、无事实损失，免费
    S3  保留最近 N 个完整轮次      —— 切点必须落在轮次边界，不能切开调用/回传配对
    S8  更早的轮次并入滚动摘要    —— 需要一次模型调用，结果缓存进会话 meta

计 token 以"上一次真实 usage"为准，没有时用启发式估算（中文 1 字≈1 token，英文约 4 字符≈1 token）。
"""

import re

CJK = re.compile(r"[\u4e00-\u9fff]")
ASCII_WORD = re.compile(r"[A-Za-z0-9_]+")


def estimate_tokens(items):
    """粗估 token：中文按字、英文按词，外加结构开销。"""
    text = ""
    for item in items:
        text += str(item.get("content") or "")
        text += str(item.get("input") or "")
        text += str(item.get("arguments") or "")
        for c in item.get("content") or []:
            if isinstance(c, dict):
                text += str(c.get("text") or "")
    cjk = len(CJK.findall(text))
    words = len(ASCII_WORD.findall(text))
    return int(cjk + words * 1.3 + len(items) * 4)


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


def build_view(items, keep_turns, summary=None):
    """构造本次请求的 input：丢弃 reasoning + 保留最近 N 轮 + 前插历史摘要。"""
    recent_src = items
    if summary:
        _, recent_src, _ = split_old_recent(items, keep_turns)
    view = []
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
    tokens = int(meta.get("last_input_tokens") or meta.get("context_tokens") or 0)
    if not tokens:
        return False, tokens, "无 token 记录"
    if tokens < limit_tokens * ratio:
        return False, tokens, "未达 %.0f%%（%d/%d）" % (ratio * 100, tokens, limit_tokens)
    updated = str(meta.get("updated") or "")
    today = updated[:10]
    import time
    if today == time.strftime("%Y-%m-%d"):
        return False, tokens, "今天仍在会话中，留到下次"
    return True, tokens, "达阈值且已跨天"