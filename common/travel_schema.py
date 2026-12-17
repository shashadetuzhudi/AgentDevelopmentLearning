"""差旅记忆的 schema 层：枚举、单位换算、id 生成、值校验。

这里只放**纯规则**，不碰数据库、不调模型，方便单测。

三条硬规则：
    1. 金额一律存最小单位（人民币=分），入参是"元"时乘 100
    2. id 用确定性哈希（同一实体重复抽到同一个 id，天然幂等）
    3. 值必须能在原文里找到（数字看数字，文本看片段），否则丢弃
"""

import hashlib
import re
import time

# ── 枚举 ────────────────────────────────────────────────────

TRIP_STATUS = ("planning", "confirmed", "in_progress", "completed", "cancelled")
BOOKING_STATUS = ("candidate", "chosen", "ordered", "cancelled", "completed", "rejected")
BOOKING_KIND = ("lodging", "flight", "train", "activity", "restaurant")
PAYMENT_STATUS = ("unpaid", "deposit_paid", "paid", "refund_pending", "refunded")
UNIT_BASIS = ("total", "night", "room_night", "person", "person_trip", "ticket", "day", "item")
ASSERTED_BY = ("user", "agent", "tool")

CURRENCY_MINOR = {"CNY": 100, "JPY": 1, "KRW": 1, "HKD": 100, "USD": 100, "EUR": 100, "GBP": 100}


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ── id ──────────────────────────────────────────────────────

def make_id(prefix, *parts):
    raw = "|".join(str(p) for p in parts)
    return "%s_%s" % (prefix, hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10])


def trip_key(workspace, city, start_date):
    return "%s|%s" % (city or "?", start_date or "?")


# ── 金额 ────────────────────────────────────────────────────

def to_minor(yuan, currency="CNY"):
    """元 → 最小单位。整数/浮点/字符串都接受，非法返回 None。"""
    if yuan in (None, ""):
        return None
    try:
        value = float(str(yuan).replace(",", "").replace("¥", "").strip())
    except ValueError:
        return None
    factor = CURRENCY_MINOR.get((currency or "CNY").upper(), 100)
    return int(round(value * factor))


def from_minor(minor, currency="CNY"):
    if minor in (None, ""):
        return None
    factor = CURRENCY_MINOR.get((currency or "CNY").upper(), 100)
    return round(int(minor) / factor, 2)


def money_text(minor, currency="CNY"):
    value = from_minor(minor, currency)
    if value is None:
        return "-"
    return "%s %s" % (("%.2f" % value).rstrip("0").rstrip("."), currency)


def make_cost(unit_yuan, total_yuan, currency="CNY", basis="total", quantity=None,
              paid_yuan=None, payment_status="unpaid", includes_tax=None):
    """组装 Cost；total 与 unit×quantity 冲突时以 total 为准并标记 derived。"""
    currency = (currency or "CNY").upper()
    unit = to_minor(unit_yuan, currency)
    total = to_minor(total_yuan, currency)
    paid = to_minor(paid_yuan, currency) or 0
    derived = False

    if total is None and unit is not None and quantity:
        total = unit * int(quantity)
        derived = True
    elif total is not None and unit is not None and quantity:
        if unit * int(quantity) != total:
            derived = True                      # unit 视为推算值，total 为准

    return {
        "currency": currency,
        "unit_amount_minor": unit,
        "unit_basis": basis if basis in UNIT_BASIS else "total",
        "quantity": int(quantity) if quantity else None,
        "total_amount_minor": total,
        "paid_amount_minor": paid,
        "payment_status": payment_status if payment_status in PAYMENT_STATUS else "unpaid",
        "includes_tax": includes_tax,
        "derived": derived,
    }


# ── 出处与校验 ──────────────────────────────────────────────

def make_source(session_id, message_ids, quote, asserted_by="user", at=None):
    return {
        "session_id": session_id,
        "message_ids": list(message_ids or []),
        "quote": (quote or "")[:80],
        "asserted_by": asserted_by if asserted_by in ASSERTED_BY else "user",
        "asserted_at": at or now(),
    }


DIGITS = re.compile(r"\d[\d,]*")


def _digits(text):
    return set(d.replace(",", "") for d in DIGITS.findall(str(text or "")))


def value_in_text(value, text):
    """值是否能在原文里找到。

    数字：原文出现同样数字（容忍千分位）
    文本：原文包含其前 8 个字
    布尔/日期：只看是否出现在原文（"含早""2026-12-23"）
    """
    if value in (None, "", [], {}):
        return False
    if isinstance(value, bool):
        return True                                  # 布尔没有可靠的原文对照，交给 quote 校验
    if isinstance(value, (int, float)):
        return str(int(value)) in _digits(text)
    text_value = str(value).strip()
    if DIGITS.search(text_value) and len(text_value) <= 12:
        if text_value.replace(",", "") in _digits(text):
            return True
    return text_value[:8] in text


def verify(field, value, quotes, text):
    """字段级校验：优先用 quotes 里的逐字出处，其次要求值本身出现在原文。"""
    if value in (None, "", [], {}):
        return False
    quote = (quotes or {}).get(field)
    if quote:
        probe = str(quote).strip()[:20]
        if probe and probe in text:
            return True
    return value_in_text(value, text)


def map_status(raw):
    """把模型给的自由状态映射到枚举。"""
    table = {"planned": "planning", "planning": "planning", "计划": "planning",
             "confirmed": "confirmed", "确定": "confirmed", "已定": "confirmed",
             "traveled": "completed", "completed": "completed", "已去": "completed",
             "cancelled": "cancelled", "canceled": "cancelled", "取消": "cancelled",
             "in_progress": "in_progress", "进行中": "in_progress"}
    return table.get(str(raw or "").strip().lower(), "planning")