"""构建文档检索索引。模型由 config.ini 的 [rag] 段决定。

    backend = http   调 llama-server（推荐，系统 python 即可跑）
    backend = local  用 transformers 直接加载（需要 torch，跑在 venv311 里）

产物落在 rag.index_dir：
    chunks.json   片段
    vectors.f32   向量（float32 裸数组）
    meta.json     「索引护照」：count / dim / pooling / normalize / fingerprint / built_at

换模型或换量化版本后必须重建，否则查询时会因护照不符被拒绝。
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from config import RAG                      # noqa: E402
from rag_tool import model_fingerprint      # noqa: E402

ROOT = os.path.dirname(HERE)
OUT_DIR = RAG["index_dir"]

SKIP_DIRS = {"logs", "sessions", "__pycache__", ".git", ".idea", "rag_index", "归档", "results"}
CHUNK_CHARS = 600
OVERLAP = 80
BATCH = 16


# ── 语料与切块 ──────────────────────────────────────────────

def collect_files():
    files = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if fn.endswith(".md"):
                files.append(os.path.join(dirpath, fn))
    return sorted(files)


def split_md(text, rel):
    chunks, buf, buf_len = [], [], 0
    for line in text.splitlines():
        if line.startswith("#") and buf_len > 200:
            chunks.append("\n".join(buf))
            buf, buf_len = [line], len(line)
            continue
        buf.append(line)
        buf_len += len(line) + 1
        if buf_len >= CHUNK_CHARS:
            chunks.append("\n".join(buf))
            tail = "\n".join(buf)[-OVERLAP:]
            buf, buf_len = [tail], len(tail)
    if buf:
        chunks.append("\n".join(buf))
    return [{"id": "c%04d" % i, "path": rel, "text": c.strip()}
            for i, c in enumerate(chunks) if len(c.strip()) > 80]


# ── 编码：HTTP 或本地 ───────────────────────────────────────

def embed_http(texts):
    payload = json.dumps({"input": texts}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        RAG["server_url"], data=payload,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=max(RAG["timeout"], 120)) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [d["embedding"] for d in data["data"]]


def embed_local(texts):
    import torch
    from transformers import AutoModel, AutoTokenizer
    if not os.path.isdir(RAG["model_path"]):
        raise RuntimeError("backend=local 需要模型目录，当前 model_path=%s" % RAG["model_path"])
    tok = AutoTokenizer.from_pretrained(RAG["model_path"])
    model = AutoModel.from_pretrained(RAG["model_path"], torch_dtype=torch.float32).eval()
    enc = tok(texts, padding=True, truncation=True, max_length=512, return_tensors="pt")
    with torch.no_grad():
        out = model(**enc)
    pos = enc["attention_mask"].sum(dim=1) - 1
    vec = out.last_hidden_state[torch.arange(len(texts)), pos, :]
    if RAG["normalize"]:
        vec = torch.nn.functional.normalize(vec, dim=-1)
    return vec.tolist()


def embed_batch(texts, backend):
    """批量编码；服务端嫌批太大（400）就二分重试，直到单条。"""
    try:
        return embed_http(texts) if backend == "http" else embed_local(texts)
    except urllib.error.HTTPError as e:
        if e.code == 400 and len(texts) > 1:
            mid = len(texts) // 2
            return embed_batch(texts[:mid], backend) + embed_batch(texts[mid:], backend)
        raise


def main():
    files = collect_files()
    chunks = []
    for path in files:
        rel = os.path.relpath(path, ROOT)
        with open(path, encoding="utf-8", errors="replace") as f:
            chunks.extend(split_md(f.read(), rel))
    print("文档 %d 个 → 片段 %d 个" % (len(files), len(chunks)))
    if not chunks:
        print("没有可索引的片段")
        return 1

    backend = RAG["backend"]
    print("backend=%s  mode=%s  model=%s" % (backend, RAG["mode"], RAG["model_path"]))
    if backend == "http":
        print("服务：%s" % RAG["server_url"])

    t0 = time.time()
    vectors = []
    for i in range(0, len(chunks), BATCH):
        batch = [c["text"] for c in chunks[i:i + BATCH]]
        try:
            vectors.extend(embed_batch(batch, backend))
        except urllib.error.URLError as e:
            print("连接失败：%s" % e)
            print("先启动服务：llama-server -m <gguf> --embeddings --pooling last --port 8788")
            return 1
        except Exception as e:
            print("编码失败：%s" % e)
            return 1
        print("  已编码 %d/%d" % (min(i + BATCH, len(chunks)), len(chunks)), flush=True)

    dim = len(vectors[0])
    if RAG["model_dim"] and dim != RAG["model_dim"]:
        print("维度不一致：模型输出 %d，配置 model_dim=%d" % (dim, RAG["model_dim"]))
        return 1

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "chunks.json"), "w", encoding="utf-8") as f:
        json.dump(chunks, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "vectors.f32"), "wb") as f:
        for vec in vectors:
            f.write(array_of(vec).tobytes())
    meta = {
        "count": len(chunks), "dim": dim,
        "pooling": RAG["pooling"], "normalize": RAG["normalize"],
        "fingerprint": model_fingerprint(),
        "model": os.path.basename(RAG["model_path"].rstrip("\\/")),
        "backend": backend,
        "docs": len(files),
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "seconds": round(time.time() - t0, 1),
    }
    with open(os.path.join(OUT_DIR, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    print("完成：%s" % meta)
    return 0


def array_of(vec):
    from array import array
    buf = array("f", vec)
    return buf


if __name__ == "__main__":
    sys.exit(main())