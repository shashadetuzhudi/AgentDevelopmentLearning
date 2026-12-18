"""统一时钟。

为什么要它：
    评测里大量问题带相对时间——"去年""明年一月""下个月"。
    如果直接用系统时间，同一个用例今天跑和一个月后跑，答案会变，
    数字就不可比了。

做法：
    设 `EVAL_NOW=2026-12-18T10:00:00` 后，全项目"现在"都取这个值。
    不设则用真实时间，行为不变。

约定：**凡是会影响业务结果的时间，都必须走这里**，不要直接 time.strftime。
"""

import os
import time
from datetime import datetime, timedelta


def _fixed():
    raw = (os.environ.get("EVAL_NOW") or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def now():
    """返回 datetime。评测模式下是固定值。"""
    return _fixed() or datetime.now()


def now_str(fmt="%Y-%m-%d %H:%M:%S"):
    return now().strftime(fmt)


def today():
    return now().strftime("%Y-%m-%d")


def iso():
    return now().strftime("%Y-%m-%dT%H:%M:%S")


def stamp():
    """用于文件名/会话名，评测模式下也稳定。"""
    return now().strftime("%Y%m%d-%H%M")


def days_between(a, b):
    """a - b，按日期算天数。参数接受 'YYYY-MM-DD' 或带时间的前缀。"""
    try:
        da = datetime.fromisoformat(str(a)[:19])
        db = datetime.fromisoformat(str(b)[:19])
        return (da - db).days
    except (ValueError, TypeError):
        return 999


def shift(**kwargs):
    """在"现在"基础上偏移，返回 datetime。"""
    return now() + timedelta(**kwargs)


def describe():
    fixed = _fixed()
    return {"mode": "fixed" if fixed else "real",
            "now": now_str(), "env": os.environ.get("EVAL_NOW", "")}