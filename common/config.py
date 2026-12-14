"""配置读取：唯一入口。

所有模块从本文件导入，不再各自解析 config.ini。
优先级：环境变量 > config.ini > 代码默认值。
"""

import configparser
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                             # 项目根目录
CFG_PATH = os.path.join(ROOT, "config.ini")

_cfg = configparser.ConfigParser()
_cfg.read(CFG_PATH, encoding="utf-8")


def _env(name, default):
    """环境变量优先；空字符串视为未设置。"""
    value = os.environ.get(name)
    return value if value else default


def _bool(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _int(value, default=0):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


# ── 模型 ────────────────────────────────────────────────────

BASE_URL = _cfg.get("qwen", "base_url").rstrip("/")
MODEL = _cfg.get("qwen", "model")
API_KEY = _env("QWEN_API_KEY", _cfg.get("qwen", "api_key", fallback="").strip())
TIMEOUT = _int(_cfg.getint("qwen", "timeout", fallback=120), 120)


# ── 检索（RAG）──────────────────────────────────────────────

def _index_dir(raw):
    path = os.path.expandvars(os.path.expanduser(raw or "common/rag_index"))
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


RAG = {
    "mode": _env("RAG_MODE", _cfg.get("rag", "mode", fallback="auto")).strip().lower(),
    "backend": _env("RAG_BACKEND", _cfg.get("rag", "backend", fallback="http")).strip().lower(),
    "server_url": _env("RAG_SERVER_URL", _cfg.get("rag", "server_url", fallback="")).strip(),
    "model_path": _env("RAG_MODEL_PATH", _cfg.get("rag", "model_path", fallback="")).strip(),
    "model_dim": _int(_env("RAG_MODEL_DIM", _cfg.get("rag", "model_dim", fallback="0"))),
    "pooling": _env("RAG_POOLING", _cfg.get("rag", "pooling", fallback="last")).strip().lower(),
    "normalize": _bool(_env("RAG_NORMALIZE", _cfg.get("rag", "normalize", fallback="true"))),
    "index_dir": _env("RAG_INDEX_DIR", _index_dir(_cfg.get("rag", "index_dir", fallback="common/rag_index"))),
    "top_k": _int(_env("RAG_TOP_K", _cfg.get("rag", "top_k", fallback="3")), 3),
    "timeout": _int(_env("RAG_TIMEOUT", _cfg.get("rag", "timeout", fallback="15")), 15),
    # 工具 RAG：按意图只发最相关的几个工具声明
    "tool_rag": _bool(_env("RAG_TOOL_RAG", _cfg.get("rag", "tool_rag", fallback="true"))),
    "tool_top_k": _int(_env("RAG_TOOL_TOP_K", _cfg.get("rag", "tool_top_k", fallback="4")), 4),
    "tool_always": [n.strip() for n in
                    _env("RAG_TOOL_ALWAYS", _cfg.get("rag", "tool_always", fallback="")).split(",")
                    if n.strip()],
}


# ── 上下文管理 ──────────────────────────────────────────────

CTX = {
    "limit_tokens": _int(_env("CTX_LIMIT", _cfg.get("context", "limit_tokens", fallback="300000")), 300000),
    "compress_ratio": float(_env("CTX_COMPRESS_RATIO",
                                 _cfg.get("context", "compress_ratio", fallback="0.75"))),
    "warn_ratio": float(_env("CTX_WARN_RATIO",
                             _cfg.get("context", "warn_ratio", fallback="0.90"))),
    "keep_turns": _int(_env("CTX_KEEP_TURNS", _cfg.get("context", "keep_turns", fallback="6")), 6),
}