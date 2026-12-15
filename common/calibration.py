"""估算校准：用真实 usage 修正本地 token 估算。

问题：`context.estimate_tokens` 是按字符数估的，中文通常**高估 30~40%**。
高估不会超支，但会让压缩/预算提前触发，白丢可用空间。

做法：每次真实调用后记一条 (估算, 真实)，取最近 N 条的比值中位数当系数。
    真实值 > 估算 → 系数上调（我们要更保守）
    真实值 < 估算 → 系数下调（放宽）

系数夹在 [0.5, 1.6]，避免个别异常样本把全局带偏。
"""

import json
import os
import statistics

from config import ROOT

STATE_DIR = os.path.join(ROOT, "state")
CALIB_FILE = os.path.join(STATE_DIR, "calibration.json")
WINDOW = 20
MIN_SAMPLES = 3
CLAMP = (0.5, 1.6)


def _load():
    try:
        with open(CALIB_FILE, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(CALIB_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def factor():
    """当前校准系数；样本不足时返回 1.0（不干预）。"""
    pairs = _load().get("pairs") or []
    if len(pairs) < MIN_SAMPLES:
        return 1.0
    ratios = [r / e for e, r in pairs[-WINDOW:] if e > 0 and r > 0]
    if not ratios:
        return 1.0
    value = statistics.median(ratios)
    return max(CLAMP[0], min(CLAMP[1], value))


def record(estimated, real):
    """记一条样本。返回更新后的系数。"""
    if estimated <= 0 or real <= 0:
        return factor()
    data = _load()
    pairs = (data.get("pairs") or [])[-WINDOW:]
    pairs.append([int(estimated), int(real)])
    data["pairs"] = pairs
    data["factor"] = round(factor(), 4)
    _save(data)
    return factor()


def stats():
    data = _load()
    pairs = data.get("pairs") or []
    if not pairs:
        return {"samples": 0, "factor": 1.0}
    est = sum(p[0] for p in pairs)
    real = sum(p[1] for p in pairs)
    return {"samples": len(pairs), "factor": round(factor(), 4),
            "avg_overestimate": round(1 - real / est, 3) if est else 0.0}