"""跨会话记忆：按需检索，不默认注入。

设计要点（与 v7 文档一致）：

1. **索引用摘要，回答用原文**
   会话的 `meta.summary` 只用来"找到"，命中后取的是该会话里**完整的一轮**
   （用户提问 + 助手回答 + 关键工具调用），不是零散句子。

2. **item 必须归一化**
   Responses 的 item 是异构的：user 的 content 是字符串，
   assistant 的 content 是 `[{type:"output_text",text:…}]` 数组，
   工具调用则把参数放在 `arguments` / `input`、结果放在 `output`。
   直接读 `content` 会把回答和工具结果全丢掉（v7.1 的真实 bug）。

3. **按轮次切块**
   一个 turn = 一条 user 到下一條 user 之前。语义完整，且不会切开 call/output 配对。

4. **先关键词，后向量**
   关键词命中快且可解释；向量只在关键词为空时兜底。
   两者都不可用时返回空，**绝不编造**。
"""

import json
import math
import os
import re

import rag_tool
from config import ROOT

SESS_ROOT = os.path.join(ROOT, "sessions")
WORD = re.compile(r"[A-Za-z0-9_]+")
CJK = re.compile(r"[\u4e00-\u9fff]")

MAX_ANSWER_CHARS = 400           # 单轮回答保留长度
MAX_TURN_CHARS = 700             # 单轮块总长度
MAX_TURNS_PER_SESSION = 2        # 每个会话最多返回几轮
MAX_K = 5
MAX_TOTAL_CHARS = 2200           # 单次 recall 总字符上限


# ── 归一化 ──────────────────────────────────────────────────

def _load_json(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _parts_text(content):
    """把 message 的 content 拆成纯文本：字符串直接返回，数组拼 output_text。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, str):
                out.append(part)
            elif isinstance(part, dict):
                if part.get("type") in ("output_text", "text"):
                    out.append(str(part.get("text") or ""))
        return "".join(out)
    return ""


def item_text(item):
    """把一条 item 归一成 (kind, text)；无用类型返回 None。"""
    typ = item.get("type")
    role = item.get("role")

    if typ == "reasoning":
        return None

    if role == "user":
        text = _parts_text(item.get("content")).strip()
        return ("用户", text) if text else None

    if typ == "message" or role == "assistant":
        text = _parts_text(item.get("content")).strip()
        return ("助手", text) if text else None

    if typ == "function_call":
        args = str(item.get("arguments") or "")[:120]
        return ("调用", "%s(%s)" % (item.get("name") or "?", args))

    if typ == "function_call_output":
        out = str(item.get("output") or "")[:200].replace("\n", " ")
        return ("结果", out) if out else None

    if typ == "custom_tool_call":
        sql = str(item.get("input") or "")[:120].replace("\n", " ")
        return ("调用", "sql_query(%s)" % sql)

    if typ == "custom_tool_call_output":
        out = str(item.get("output") or "")[:200].replace("\n", " ")
        return ("结果", out) if out else None

    return None


def turns_of(items):
    """按轮次切块：每条 user 开启一轮，直到下一条 user。"""
    turns, cur = [], None
    for item in items or []:
        kind_text = item_text(item)
        is_user = item.get("role") == "user"
        if is_user:
            if cur:
                turns.append(cur)
            ask = kind_text[1] if kind_text else ""
            cur = {"ask": ask, "answer": "", "tools": [], "raw": ["用户：" + ask]}
            continue
        if cur is None or not kind_text:
            continue
        kind, text = kind_text
        if kind == "助手" and not cur["answer"]:
            cur["answer"] = text[:MAX_ANSWER_CHARS]
        if kind == "调用":
            name = text.split("(")[0]
            if name not in cur["tools"]:
                cur["tools"].append(name)
        cur["raw"].append("%s：%s" % (kind, text))
    if cur:
        turns.append(cur)
    for turn in turns:
        turn["text"] = "\n".join(turn["raw"])[:MAX_TURN_CHARS]
    return turns


# ── 索引：会话清单 ──────────────────────────────────────────

def sessions_of(workspace=None):
    """列出某工作区（或全部）的会话：{name, workspace, summary, updated, path}"""
    out = []
    roots = []
    if workspace:
        roots = [(workspace, os.path.join(SESS_ROOT, workspace))]
    elif os.path.isdir(SESS_ROOT):
        for d in sorted(os.listdir(SESS_ROOT)):
            full = os.path.join(SESS_ROOT, d)
            if os.path.isdir(full):
                roots.append((d, full))
    for ws, root in roots:
        if not os.path.isdir(root):
            continue
        for fn in sorted(os.listdir(root)):
            if not fn.endswith(".json"):
                continue
            data = _load_json(os.path.join(root, fn))
            if not data:
                continue
            out.append({
                "name": data.get("name") or fn[:-5],
                "workspace": ws,
                "summary": data.get("summary") or "",
                "updated": data.get("updated") or "",
                "path": os.path.join(root, fn),
            })
    return out


# ── 检索 ────────────────────────────────────────────────────

def _terms(text):
    """拆词：中文按二元组，英文按单词小写。"""
    text = str(text or "")
    words = set(w.lower() for w in WORD.findall(text))
    cjk = "".join(CJK.findall(text))
    bigrams = set(cjk[i:i + 2] for i in range(len(cjk) - 1))
    return words | bigrams


def _score(query_terms, text):
    if not query_terms:
        return 0.0
    low = text.lower()
    hits = sum(1 for t in query_terms if t in low)
    return hits / len(query_terms)


def _session_turns(row):
    data = _load_json(row["path"]) or {}
    return turns_of(data.get("items") or [])


def _session_text(row):
    """摘要 + 每轮的用户提问与回答摘要，作为打分语料。"""
    turns = _session_turns(row)
    body = " ".join((t["ask"] + " " + t["answer"][:120]) for t in turns)
    return (row["summary"] + " " + body)[:1500]


def search(query, workspace=None, k=3, use_vectors=True):
    """在会话摘要 + 轮次内容上检索。返回 [(score, session_dict)]。"""
    rows = sessions_of(workspace)
    if not rows:
        return [], "没有可检索的会话"
    k = max(1, min(int(k or 3), MAX_K))

    qt = _terms(query)
    scored = []
    for row in rows:
        s = _score(qt, row["summary"]) * 1.0
        if qt and s < 1.0:
            s = max(s, _score(qt, _session_text(row)) * 0.7)
        if qt and not s:
            s = _score(qt, row["name"]) * 0.3
        if s > 0:
            scored.append((s, row))
    scored.sort(key=lambda x: (-x[0], x[1].get("updated") or ""), reverse=False)

    if scored or not use_vectors:
        return scored[:k], "keyword" if scored else "no-hit"

    vec, err = rag_tool.embed_query(query)
    if vec is None:
        return [], "keyword 无命中，向量不可用（%s）" % err

    cos = []
    for row in rows:
        v2, _ = rag_tool.embed_query(_session_text(row)[:500])
        if v2 is None:
            continue
        dot = sum(a * b for a, b in zip(vec, v2))
        n1 = math.sqrt(sum(a * a for a in vec)) or 1
        n2 = math.sqrt(sum(b * b for b in v2)) or 1
        cos.append((dot / (n1 * n2), row))
    cos.sort(key=lambda x: -x[0])
    return cos[:k], "vector"


# ── 取原文：按轮次 ──────────────────────────────────────────

def turns_hit(row, query, limit=MAX_TURNS_PER_SESSION):
    """从会话里挑最相关的若干**完整轮次**（提问 + 回答 + 工具名）。"""
    turns = _session_turns(row)
    if not turns:
        return []
    qt = _terms(query)
    scored = [(_score(qt, t["text"]), t) for t in turns]
    scored.sort(key=lambda x: -x[0])
    picked = [t for s, t in scored if s > 0][:limit] or [t for _, t in scored[-limit:]]

    out = []
    for turn in picked:
        answer = turn["answer"].strip()
        if len(answer) > MAX_ANSWER_CHARS:
            answer = answer[:MAX_ANSWER_CHARS] + "…"
        out.append({
            "ask": turn["ask"][:200],
            "answer": answer or "（该轮没有文字回答）",
            "tools": turn["tools"][:5],
        })
    return out


_SEEN = {}                       # 同一进程内相同查询只算一次


def reset_cache():
    """一轮结束时清掉去重缓存。"""
    _SEEN.clear()


def recall(query, workspace=None, k=3):
    """给模型用的主入口。返回可直接塞进工具结果的 dict。"""
    key = (query.strip(), workspace or "")
    if key in _SEEN:
        return {"query": query, "how": "cached", "found": 0,
                "note": "这个查询本轮已经查过了，结果见上一次返回。请基于已有结果作答，不要重复检索。"}
    _SEEN[key] = True

    hits, how = search(query, workspace, k)
    if not hits:
        return {"query": query, "how": how, "found": 0,
                "note": "没有检索到相关历史。不要编造，直接告诉用户没找到。"}

    results, budget = [], MAX_TOTAL_CHARS
    for score, row in hits:
        if budget <= 0:
            break
        entry = {"session": row["name"], "updated": row["updated"],
                 "summary": row["summary"][:80], "score": round(float(score), 3),
                 "turns": []}
        for turn in turns_hit(row, query):
            size = len(turn["ask"]) + len(turn["answer"])
            if budget - size < 0 and entry["turns"]:
                break
            entry["turns"].append(turn)
            budget -= size
        if entry["turns"]:
            results.append(entry)

    return {"query": query, "how": how, "found": len(results),
            "scanned": len(sessions_of(workspace)),
            "results": results,
            "note": "turns 里是完整的一轮（用户问了什么、助手答了什么、用了哪些工具）；"
                    "引用时说明来自哪个会话与日期。"}


def stats(workspace=None):
    rows = sessions_of(workspace)
    return {"workspaces": len(set(r["workspace"] for r in rows)),
            "sessions": len(rows),
            "summarized": sum(1 for r in rows if r["summary"])}