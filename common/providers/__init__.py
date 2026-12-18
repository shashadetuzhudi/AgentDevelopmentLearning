"""数据来源抽象层。

为什么需要这一层：
    工具（`get_weather` / `convert_currency` …）是对**模型**的契约，不该随数据源变。
    真实 API、缓存、模拟数据都只是"同一个问题的不同答案来源"。

    于是把"取数"从工具里抽出来：

        工具层  get_weather(city, date)          名字/参数/返回结构不变
          ↓
        来源层  fetch_weather(...)                选哪个 provider 由配置决定
          ├ RealProvider     真实 HTTP
          ├ CacheProvider    本地缓存（Mongo）
          └ MockProvider     离线模拟（评测与兜底）
          ↓
        数据层  HTTP / MongoDB / mock_data.py

统一返回信封（envelope）：
    {
      ...业务字段...,
      "source": "open-meteo" | "cache" | "mock",
      "asof":   "2026-12-18T10:00:00",   # 数据时间
      "stale":  false,                    # 是否为降级数据
      "mock":   false                     # 是否为模拟数据
    }

三个标记是这一层的核心价值：**降级不可怕，隐瞒降级才可怕。**
"""

import os

import clock
from config import ROOT


class ProviderError(Exception):
    """取数失败。调用方据此决定降级。"""


def envelope(data, source, asof=None, stale=False, mock=False, **extra):
    """给业务数据套上"来源三件套"，额外字段（如 reason）原样带上。"""
    out = dict(data or {})
    out.update({
        "source": source,
        "asof": asof or clock.iso(),
        "stale": bool(stale),
        "mock": bool(mock),
    })
    out.update(extra)
    return out


# ── 模式 ────────────────────────────────────────────────────
# mock  只用模拟数据（评测强制）
# real  只走真实 API，失败即报错
# auto  真实 → 缓存 → 模拟，逐级降级（默认）

def mode():
    raw = (os.environ.get("DATA_MODE") or "").strip().lower()
    if raw in ("mock", "real", "auto"):
        return raw
    try:
        from config import DATA
        value = str(DATA.get("mode") or "auto").lower()
        return value if value in ("mock", "real", "auto") else "auto"
    except Exception:
        return "auto"


def describe():
    return {"mode": mode(), "now": clock.iso(),
            "mock": mode() == "mock",
            "allow_fallback": True}