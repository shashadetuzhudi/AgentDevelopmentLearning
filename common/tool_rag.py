"""工具 RAG：按当前意图只发送最相关的几个工具声明。

为什么：工具声明是**每轮都要重发**的固定开销。工具越多，占的输入 token 越多，
还更容易让模型选错。检索负责粗筛（N → K），模型负责精筛（K → 1）。

索引按工具名做键，因此**支持增量**：
    新增工具   → 只编码新工具，追加
    改描述     → 只重编码该工具（文本指纹变了）
    删工具     → 从索引里剔除
    换模型     → 全量重建（向量空间变了）

索引文件放在 rag.index_dir 下：
    tools.json           [{name, text, hash}]
    tool_vectors.f32     float32 裸数组
    tools_meta.json      护照：dim / pooling / normalize / fingerprint / built_at
"""

import hashlib
import json
import math
import os
import sys
import urllib.error
import urllib.request
from array import array

from config import RAG
from rag_tool import TOKEN, bm25_search, embed_query, model_fingerprint, passport_issues

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = {"tools": "tools.json", "vec": "tool_vectors.f32", "meta": "tools_meta.json"}

_cache = {"index": None}


def _path(key):
    return os.path.join(RAG["index_dir"], FILES[key])


def tool_text(spec):
    """把一个工具声明压成用于检索的文本（名称 + 描述 + 参数名与说明）。"""
    fn = spec.get("function", spec)
    parts = [fn.get("name", ""), fn.get("description", "")]
    for pname, pinfo in (fn.get("parameters") or {}).get("properties", {}).items():
        parts.append(pname)
        if isinstance(pinfo, dict) and pinfo.get("description"):
            parts.append(str(pinfo["description"]))
    return "\n".join(p for p in parts if p)


def _hash(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:12]


# ── 建索引（增量）────────────────────────────────────────────

def build(all_tools, force=False):
    """按工具名增量更新索引。返回 (新增/更新数, 删除数, 总数)。"""
    os.makedirs(RAG["index_dir"], exist_ok=True)
    old_rows, old_vecs = [], []
    if os.path.exists(_path("tools")) and os.path.exists(_path("vec")) and not force:
        with open(_path("tools"), encoding="utf-8") as f:
            old_rows = json.load(f)
        with open(_path("vec"), "rb") as f:
            buf = array("f")
            buf.frombytes(f.read())
        dim = int(RAG["model_dim"] or 0)
        if dim and len(buf) == dim * len(old_rows):
            old_vecs = [buf[i * dim:(i + 1) * dim] for i in range(len(old_rows))]
        else:
            old_rows, old_vecs = [], []

    by_name = {r["name"]: (r, v) for r, v in zip(old_rows, old_vecs)}
    rows, vecs, added, removed = [], [], 0, 0

    for spec in all_tools:
        name = spec.get("function", spec).get("name")
        text = tool_text(spec)
        h = _hash(text)
        if name in by_name and by_name[name][0].get("hash") == h:
            rows.append(by_name[name][0])
            vecs.append(by_name[name][1])
            continue
        vec, err = embed_query(text)            # 只编码变化的那一个
        if err:
            return None, err
        rows.append({"name": name, "text": text, "hash": h})
        vecs.append(vec)
        added += 1

    names_now = {spec.get("function", spec).get("name") for spec in all_tools}
    removed = len([n for n in by_name if n not in names_now])

    with open(_path("tools"), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    with open(_path("vec"), "wb") as f:
        for vec in vecs:
            f.write(array("f", vec).tobytes())
    meta = {"count": len(rows), "dim": len(vecs[0]) if vecs else 0,
            "pooling": RAG["pooling"], "normalize": RAG["normalize"],
            "fingerprint": model_fingerprint(), "backend": RAG["backend"]}
    with open(_path("meta"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    return added, removed, len(rows)


def ensure(all_tools):
    """保证索引覆盖当前全部工具。

    为什么需要：加了新工具（如 v10 的 delegate）却忘了重建索引时，
    check_sync 会报"未入索引"，而 build() 需要 embedding 服务——
    服务没起时就永远补不上。这里退一步：**先补文本，向量置零**，
    让 BM25 还能召回；等 embedding 恢复后再 build() 生成真向量。
    """
    rows, vecs, err = load()
    if err or rows is None:
        return False, "索引不可用：%s" % str(err)[:80]

    have = {r.get("name") for r in rows}
    missing = [s for s in all_tools
               if (s.get("function") or s).get("name") not in have]
    if not missing:
        return True, "索引已覆盖全部工具（%d 个）" % len(rows)

    dim = int((vecs[0] and len(vecs[0])) or 0) if vecs else 0
    if not dim:
        try:
            from config import RAG as _RAG
            dim = int(_RAG["model_dim"] or 0)
        except Exception:
            dim = 0

    for spec in missing:
        name = (spec.get("function") or spec).get("name")
        text = tool_text(spec)
        vec, err2 = embed_query(text)
        if err2 or vec is None:
            vec = [0.0] * dim          # 占位：BM25 仍可命中，向量检索暂不参与
        rows.append({"name": name, "text": text, "hash": _hash(text),
                     "no_vector": bool(err2)})
        vecs.append(vec)

    with open(_path("tools"), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    with open(_path("vec"), "wb") as f:
        for vec in vecs:
            f.write(array("f", vec).tobytes())

    _cache["index"] = None             # 让下一次 load() 重新读盘
    return True, "已补入 %d 个工具（向量待重建）" % len(missing)


# ── 读取与检索 ──────────────────────────────────────────────

def load():
    if _cache["index"] is not None:
        return _cache["index"]
    for key in ("tools", "vec", "meta"):
        if not os.path.exists(_path(key)):
            _cache["index"] = (None, None, "工具索引不存在：%s" % _path("tools"))
            return _cache["index"]
    with open(_path("tools"), encoding="utf-8") as f:
        rows = json.load(f)
    with open(_path("meta"), encoding="utf-8") as f:
        meta = json.load(f)
    issues = passport_issues(meta)
    if issues:
        _cache["index"] = (None, None, "工具索引与配置不兼容：" + "；".join(issues))
        return _cache["index"]
    buf = array("f")
    with open(_path("vec"), "rb") as f:
        buf.frombytes(f.read())
    dim = int(meta.get("dim") or 0)
    if dim and len(buf) == dim * len(rows):
        vecs = [buf[i * dim:(i + 1) * dim] for i in range(len(rows))]
    else:
        vecs = None
    _cache["index"] = (rows, vecs, None)
    return _cache["index"]


def semantic_scores(query, rows, vecs):
    qv, err = embed_query(query)
    if err or not qv:
        return None, err or "查询向量不可用"
    return [sum(a * b for a, b in zip(v, qv)) for v in vecs], None


def select_tools(query, all_tools, k=None):
    """按查询挑 top-k 工具名。返回 (名单, 说明)。索引不可用时返回 (None, 原因)。"""
    rows, vecs, err = load()
    if err:
        return None, err
    k = k or int(RAG.get("tool_top_k") or 4)
    scores = None
    if vecs:
        scores, sem_err = semantic_scores(query, rows, vecs)
        if scores is None:
            err = sem_err
    if scores is None:                       # BM25 兜底
        pairs = bm25_search(query, [{"text": r["text"]} for r in rows], k)
        names = [next(r["name"] for r in rows if r["text"] == c["text"]) for _, c in pairs]
        return names, "bm25(%s)" % (err or "no-vectors")
    ranked = sorted(zip(scores, rows), key=lambda x: -x[0])[:k]
    return [r["name"] for _, r in ranked], "vector"


def stats():
    rows, vecs, err = load()
    if err:
        return {"available": False, "reason": err}
    return {"available": True, "count": len(rows or []), "dim": len(vecs[0]) if vecs else 0}


# ── 命令行：建 / 查 ─────────────────────────────────────────

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import tools as tool_module

    if len(sys.argv) > 1 and sys.argv[1] == "query":
        names, how = select_tools(" ".join(sys.argv[2:]), tool_module.TOOLS)
        print("选中：%s（%s）" % (names, how))
        raise SystemExit(0)

    added, removed, total = build(tool_module.TOOLS, force="--force" in sys.argv)
    if added is None:
        print("建索引失败：%s" % removed)
        raise SystemExit(1)
    print("工具索引：新增/更新 %d，删除 %d，共 %d" % (added, removed, total))


def check_sync(all_tools):
    """比对工具定义与索引是否一致。返回 (ok, 说明)。

    不重建、不改文件，只报告——加了工具却忘了重建索引时，
    检索会"悄悄选不到"新工具，这类故障不报错，最难查。
    """
    rows, vecs, err = load()
    if err:
        return False, "工具索引不可用：%s。运行 python common\\tool_rag.py" % err
    indexed = set(r.get("name") for r in (rows or []))
    current = set()
    for spec in all_tools:
        flat = spec.get("function") or spec
        name = flat.get("name")
        if name:
            current.add(name)
    missing = current - indexed
    extra = indexed - current
    if not missing and not extra:
        return True, "索引与工具定义一致（%d 个）" % len(current)
    parts = []
    if missing:
        parts.append("未入索引：%s" % "、".join(sorted(missing)))
    if extra:
        parts.append("索引里多余：%s" % "、".join(sorted(extra)))
    return False, "；".join(parts) + "。运行 python common\\tool_rag.py 重建"
