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
    path = path if os.path.isabs(path) else os.path.join(ROOT, path)
    return os.path.normpath(path)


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

# ── 交互与预算（v6）────────────────────────────────────────

UI = {
    "stream": _bool(_env("UI_STREAM", _cfg.get("ui", "stream", fallback="true"))),
    "approve": _bool(_env("UI_APPROVE", _cfg.get("ui", "approve", fallback="true"))),
}

BUDGET = {
    "max_input_tokens": _int(_env("BUDGET_MAX_INPUT",
                                  _cfg.get("budget", "max_input_tokens", fallback="24000")), 24000),
    "max_session_tokens": _int(_env("BUDGET_MAX_SESSION",
                                    _cfg.get("budget", "max_session_tokens", fallback="200000")), 200000),
    "max_rounds": _int(_env("BUDGET_MAX_ROUNDS", _cfg.get("budget", "max_rounds", fallback="8")), 8),
}

# ── 工作区与权限 ────────────────────────────────────────────

def _expand(path):
    path = os.path.expandvars(os.path.expanduser(str(path or "").strip()))
    path = path if os.path.isabs(path) else os.path.join(ROOT, path)
    return os.path.normpath(path)


def _load_workspaces():
    """遍历 [workspace:名字] 段。"""
    out = {}
    for sec in _cfg.sections():
        if not sec.startswith("workspace:"):
            continue
        name = sec.split(":", 1)[1].strip()
        out[name] = {
            "name": name,
            "path": _expand(_cfg.get(sec, "path", fallback="")),
            "mode": _cfg.get(sec, "mode", fallback="workspace").strip().lower(),
            "rules": _cfg.get(sec, "rules", fallback="agent.md").strip(),
            "preauth": [x.strip() for x in
                        _cfg.get(sec, "preauth", fallback="").split(",") if x.strip()],
            "quota_per_day": _int(_cfg.get(sec, "quota_per_day", fallback="0")),
        }
    return out


WORKSPACES = _load_workspaces()
DEFAULT_WORKSPACE = _env("WORKSPACE", _cfg.get("workspace", "default", fallback="main"))


# ── 邮件 ────────────────────────────────────────────────────

MAIL = {
    "smtp_host": _env("MAIL_SMTP_HOST", _cfg.get("mail", "smtp_host", fallback="smtp.qq.com")),
    "smtp_port": _int(_env("MAIL_SMTP_PORT", _cfg.get("mail", "smtp_port", fallback="465")), 465),
    "user": _env("MAIL_USER", _cfg.get("mail", "user", fallback="")).strip(),
    "auth_code_env": _env("MAIL_AUTH_CODE_ENV",
                          _cfg.get("mail", "auth_code_env", fallback="QQ_MAIL_AUTH_CODE")).strip(),
    "to_allowlist": _env("MAIL_TO_ALLOWLIST",
                         _cfg.get("mail", "to_allowlist", fallback="")).strip(),
    "daily_quota": _int(_env("MAIL_DAILY_QUOTA", _cfg.get("mail", "daily_quota", fallback="5")), 5),
    "dry_run": _bool(_env("MAIL_DRY_RUN", _cfg.get("mail", "dry_run", fallback="true"))),
}

# ── 差旅存储 ────────────────────────────────────────────────

MONGO = {
    "enabled": _bool(_env("MONGO_ENABLED", _cfg.get("mongo", "enabled", fallback="true"))),
    "uri": _env("MONGO_URI", _cfg.get("mongo", "uri", fallback="mongodb://127.0.0.1:27017")),
    "db": _env("MONGO_DB", _cfg.get("mongo", "db", fallback="travelPlan")),
}

# ── 数据源（v9）────────────────────────────────────────────

DATA = {
    "mode": _env("DATA_MODE", _cfg.get("data", "mode", fallback="auto")).strip().lower(),
    "store_db": _env("AGENT_DATA_DB", _cfg.get("data", "store_db", fallback="agent_data")),
    "refresh_enabled": _bool(_env("REFRESH_ENABLED",
                                  _cfg.get("data", "refresh_enabled", fallback="true"))),
}