"""文档检索工具（RAG）：在项目文档库里找相关片段。

索引由 build_index.py 生成，落在配置项 rag.index_dir：
    chunks.json   片段 [{id, path, text}]
    vectors.f32   向量（float32 裸数组，count × dim）
    meta.json     「索引护照」：count / dim / pooling / normalize / fingerprint / built_at

**换模型必须重建索引**：索引里存了模型指纹、维度、池化与归一化方式；
与当前配置不一致时拒绝使用，不做静默降级（见 mode=vector 与 mode=auto 的区别）。

三种模式：
    bm25    只用关键词（零依赖、毫秒级）
    vector  只用向量；模型或索引不可用直接报错
    auto    有向量用向量，失败降 BM25（返回里会写明降级原因）
"""

import json
import math
import os
import re
import urllib.error
import urllib.request
from array import array

from config import RAG

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_cache = {"index": None, "local": None}

TOKEN = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]+")


# ── 索引护照 ────────────────────────────────────────────────

def model_fingerprint(path=None):
    """模型指纹：文件名 + 字节数。毫秒级，足以区分模型与量化版本。"""
    path = path or RAG["model_path"]
    if not path:
        return "unset"
    full = path if os.path.isabs(path) else os.path.join(ROOT, path)
    if os.path.isdir(full):
        cfg_path = os.path.join(full, "config.json")
        size = os.path.getsize(cfg_path) if os.path.exists(cfg_path) else 0
        return "%s|%d" % (os.path.basename(full.rstrip("\\/")), size)
    if os.path.exists(full):
        return "%s|%d" % (os.path.basename(full), os.path.getsize(full))
    return "missing:%s" % os.path.basename(full)


def passport_issues(meta):
    """比对索引护照与当前配置，返回问题列表（空表示兼容）。

    严格模式：护照字段缺失也算不兼容——旧索引没有指纹，就无法证明它和当前模型同一空间。
    """
    issues = []
    if not meta.get("fingerprint"):
        issues.append("索引缺少模型指纹（旧版索引）")
    elif meta["fingerprint"] != model_fingerprint():
        issues.append("模型改变：索引 %s，当前 %s" % (meta["fingerprint"], model_fingerprint()))
    if RAG["model_dim"] and meta.get("dim") != RAG["model_dim"]:
        issues.append("维度不符：索引 %s，配置 %s" % (meta.get("dim"), RAG["model_dim"]))
    if meta.get("pooling") != RAG["pooling"]:
        issues.append("池化不符：索引 %s，配置 %s" % (meta.get("pooling"), RAG["pooling"]))
    if meta.get("normalize") is None or bool(meta["normalize"]) != RAG["normalize"]:
        issues.append("归一化不符：索引 %s，配置 %s" % (meta.get("normalize"), RAG["normalize"]))
    return issues


# ── 索引读取 ────────────────────────────────────────────────

def load_index():
    """返回 (chunks, vectors, meta, error)。error 非空表示不可用。"""
    if _cache["index"] is not None:
        return _cache["index"]
    idx = RAG["index_dir"]
    paths = {k: os.path.join(idx, n) for k, n in
             (("chunks", "chunks.json"), ("meta", "meta.json"), ("vec", "vectors.f32"))}
    if not (os.path.exists(paths["chunks"]) and os.path.exists(paths["meta"])):
        _cache["index"] = (None, None, {}, "索引不存在：%s" % idx)
        return _cache["index"]
    with open(paths["chunks"], encoding="utf-8") as f:
        chunks = json.load(f)
    with open(paths["meta"], encoding="utf-8") as f:
        meta = json.load(f)

    issues = passport_issues(meta)
    if issues:
        _cache["index"] = (chunks, None, meta, "索引与当前配置不兼容，请重建：" + "；".join(issues))
        return _cache["index"]

    vectors = None
    if os.path.exists(paths["vec"]) and meta.get("dim"):
        buf = array("f")
        with open(paths["vec"], "rb") as f:
            buf.frombytes(f.read())
        dim = int(meta["dim"])
        if len(buf) == dim * len(chunks):
            vectors = [buf[i * dim:(i + 1) * dim] for i in range(len(chunks))]
    _cache["index"] = (chunks, vectors, meta, None)
    return _cache["index"]


# ── 查询编码：HTTP 或本地 ───────────────────────────────────

def _embed_http(text):
    payload = json.dumps({"input": [text]}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        RAG["server_url"], data=payload,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=RAG["timeout"]) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    vec = data["data"][0]["embedding"]
    return vec if isinstance(vec, list) else None


def _embed_local(text):
    if _cache["local"] is None:
        try:
            import torch
            from transformers import AutoModel, AutoTokenizer
            tok = AutoTokenizer.from_pretrained(RAG["model_path"])
            model = AutoModel.from_pretrained(RAG["model_path"], torch_dtype=torch.float32)
            model.eval()
            _cache["local"] = (torch, tok, model)
        except Exception as e:
            _cache["local"] = ("error", str(e))
    if isinstance(_cache["local"], tuple) and _cache["local"][0] == "error":
        return None
    torch, tok, model = _cache["local"]
    enc = tok([text], padding=True, truncation=True, max_length=512, return_tensors="pt")
    with torch.no_grad():
        out = model(**enc)
    pos = int(enc["attention_mask"].sum(dim=1)[0]) - 1      # last-token pooling
    vec = out.last_hidden_state[0, pos, :].tolist()
    if RAG["normalize"]:
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        vec = [v / norm for v in vec]
    return vec


def embed_query(text):
    """返回 (向量, 错误说明)。"""
    try:
        vec = _embed_http(text) if RAG["backend"] == "http" else _embed_local(text)
    except urllib.error.URLError as e:
        return None, "embedding 服务不可达（%s）：先启动 llama-server" % e
    except Exception as e:
        return None, "embedding 调用失败（%s）" % e
    if not vec:
        return None, "embedding 返回为空"
    return vec, None


# ── BM25 兜底 ───────────────────────────────────────────────

def _tokens(text):
    out = []
    for m in TOKEN.finditer(text.lower()):
        tok = m.group()
        if tok.isascii():
            out.append(tok)
        else:
            out.extend(tok)
            out.extend(tok[i:i + 2] for i in range(len(tok) - 1))
    return out


def bm25_search(query, chunks, k):
    qs = set(_tokens(query))
    docs = [_tokens(c.get("text", "")) for c in chunks]
    n = len(docs) or 1
    avg = sum(len(d) for d in docs) / n or 1.0
    df = {}
    for d in docs:
        for t in set(d):
            df[t] = df.get(t, 0) + 1
    k1, b = 1.5, 0.75
    scored = []
    for chunk, d in zip(chunks, docs):
        tf = {}
        for t in d:
            tf[t] = tf.get(t, 0) + 1
        score = 0.0
        for t in qs & set(tf):
            idf = math.log(1 + (n - df.get(t, 0) + 0.5) / (df.get(t, 0) + 0.5))
            score += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(d) / avg))
        if score > 0:
            scored.append((score, chunk))
    scored.sort(key=lambda x: -x[0])
    return scored[:k]


# ── 工具实现 ────────────────────────────────────────────────

def search_docs(args):
    query = str(args.get("query") or "").strip()
    if not query:
        return {"error": "query 为空"}
    k = max(1, min(int(args.get("k") or RAG["top_k"]), 5))
    # mode 允许调用时覆盖（排查与评测需要强制 bm25 以保证确定性），
    # 默认仍取配置——原来这里恒读配置，传 mode 参数完全不生效。
    mode = str(args.get("mode") or RAG["mode"]).strip().lower()
    if mode not in ("auto", "vector", "bm25"):
        mode = RAG["mode"]
    chunks, vectors, meta, index_err = load_index()

    if mode == "bm25":
        if not chunks:
            return {"error": index_err or "索引不存在"}
        hits = bm25_search(query, chunks, k)
        return _pack("bm25", hits, meta, None)

    qv, embed_err = embed_query(query) if chunks else (None, index_err)
    if vectors and qv:
        scored = sorted(((sum(a * b for a, b in zip(v, qv)), c) for v, c in zip(vectors, chunks)),
                        key=lambda x: -x[0])[:k]
        return _pack("vector", scored, meta, None)

    reason = index_err or embed_err or "向量不可用"
    if mode == "vector":
        return {"error": "向量检索不可用：%s" % reason}
    if not chunks:
        return {"error": index_err or "索引不存在"}
    hits = bm25_search(query, chunks, k)
    return _pack("bm25", hits, meta, reason)


def _pack(mode, hits, meta, fallback_reason):
    out = {
        "mode": mode if not fallback_reason else "%s(fallback: %s)" % (mode, fallback_reason),
        "index": {"chunks": len(hits) and meta.get("count"), "model": meta.get("model"),
                  "dim": meta.get("dim"), "built_at": meta.get("built_at")},
        "hits": [{"path": c.get("path"), "score": round(float(s), 4),
                  "snippet": (c.get("text") or "")[:600]} for s, c in hits],
    }
    return out


FUNCS = {"search_docs": search_docs}

TOOLS = [
    {
        "type": "function",
        "name": "search_docs",
        "description": (
            "在项目文档库（设计文档、技术规范、README 等）里检索相关片段，返回文件路径与原文摘要。"
            "什么时候用：用户问「我们之前怎么设计的」「某个约定是什么」「文档里写过什么」这类"
            "需要在项目资料里找答案的问题。什么时候别用：算术用 calculate，汇率用 convert_currency，"
            "已知具体文件路径要读全文用 read_file。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索问题或关键词，用自然语句效果更好"},
                "k": {"type": "integer", "description": "返回几条，默认取配置，上限 5"},
            },
            "required": ["query"],
        },
    },
]