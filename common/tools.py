"""工具定义 + 实现 + 执行。对话流程不在这里。

工具清单（两个来源）：
    本文件       calculate / convert_currency
    file_tools   read_file / write_file / list_dir / system_info（沙箱在项目目录内）
    rag_tool     search_docs（文档检索，BM25 或本地向量）
"""

import json
import providers.registry as data_source
import re

from file_tools import FUNCS as _FILE_FUNCS, TOOLS as _FILE_TOOLS
from rag_tool import FUNCS as _RAG_FUNCS, TOOLS as _RAG_TOOLS
from mail_tools import FUNCS as _MAIL_FUNCS, TOOLS as _MAIL_TOOLS
from memory_tools import FUNCS as _MEM_FUNCS, TOOLS as _MEM_TOOLS
from trip_tools import FUNCS as _TRIP_FUNCS, TOOLS as _TRIP_TOOLS
from travel_tools import FUNCS as _TRAVEL_FUNCS, TOOLS as _TRAVEL_TOOLS

# 演示用固定汇率：1 单位外币 = RATES[x] 人民币。不是实时行情。
RATES = {
    "CNY": 1.0,
    "USD": 7.10,
    "EUR": 7.72,
    "JPY": 0.0468,
    "HKD": 0.910,
    "GBP": 9.05,
    "KRW": 0.0051,
}

SAFE_EXPR = re.compile(r"^[0-9+\-*/%.() ]+$")


def calculate(args):
    """算数学表达式。先卡字符集，不用裸 eval。"""
    expr = str(args.get("expression", "")).strip()
    if not expr:
        return "错误：expression 是空的"
    if not SAFE_EXPR.match(expr):
        return "错误：表达式只能包含数字和 + - * / % ( ) 和空格，收到：%s" % expr
    try:
        return str(eval(expr, {"__builtins__": {}}, {}))
    except Exception as e:
        return "错误：算不出来（%s）" % e


def convert_currency(args):
    """按数据源换算。返回两位小数字符串，格式与原来一致。"""
    try:
        amount = float(args.get("amount"))
    except (TypeError, ValueError):
        return "错误：amount 必须是数字"
    src = str(args.get("from_currency") or "").upper()
    dst = str(args.get("to_currency") or "").upper()
    date = str(args.get("date") or "").strip() or None
    try:
        result = data_source.fx(amount, src, dst, date)
    except KeyError:
        return "错误：不支持的币种。可用：%s" % "、".join(sorted(RATES))
    except Exception as e:
        return "错误：取数失败（%s）" % e
    return "%.2f" % result["result"]


FUNCS = {"calculate": calculate, "convert_currency": convert_currency}
FUNCS.update(_FILE_FUNCS)
FUNCS.update(_RAG_FUNCS)
FUNCS.update(_TRAVEL_FUNCS)
FUNCS.update(_TRIP_FUNCS)
FUNCS.update(_MAIL_FUNCS)
FUNCS.update(_MEM_FUNCS)


def _nested(flat):
    """把扁平的 Responses 声明转成 Chat Completions 的嵌套形状。"""
    body = {k: v for k, v in flat.items() if k != "type"}
    return {"type": "function", "function": body}

# 模型看到的就是这里。描述写得越具体，它调得越准。
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": "计算数学表达式，支持 + - * / % ** 和括号。需要做算术时用，不要自己心算。",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "纯数学表达式，例如 (100-30)/2、7.1*300",
                    }
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "convert_currency",
            "description": (
                "按内置固定汇率表换算货币（离线演示汇率，不是实时行情）。"
                "用户问某金额折合多少另一种货币时用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "amount": {"type": "number", "description": "金额数字"},
                    "from_currency": {"type": "string", "description": "原币种代码，如 USD、CNY、EUR"},
                    "to_currency": {"type": "string", "description": "目标币种代码，如 CNY、JPY"},
                "date": {"type": "string",
                         "description": "可选：历史汇率日期 YYYY-MM-DD；不传用最新汇率"},
                },
                "required": ["amount", "from_currency", "to_currency"],
            },
        },
    },
] + [_nested(t) for t in _FILE_TOOLS + _RAG_TOOLS + _TRAVEL_TOOLS + _MAIL_TOOLS + _MEM_TOOLS + _TRIP_TOOLS]


def execute(call):
    """模型的一次工具请求 → 一段结果字符串。任何错误都变成字符串，不抛。"""
    name = call["function"]["name"]
    raw = call["function"].get("arguments") or "{}"
    try:
        args = json.loads(raw)
    except json.JSONDecodeError:
        return "错误：arguments 不是合法 JSON，收到：%s" % raw
    if name not in FUNCS:
        return "错误：没有名为 %s 的工具，可用：%s" % (name, "、".join(FUNCS))
    shown = json.dumps(args, ensure_ascii=False)
    print("  [调用] %s(%s)" % (name, shown[:160] + ("…" if len(shown) > 160 else "")))
    try:
        result = FUNCS[name](args)
    except Exception as e:
        result = "错误：工具执行异常（%s）" % e
    if not isinstance(result, str):                # 结构化结果统一序列化
        result = json.dumps(result, ensure_ascii=False)
    print("  [结果] %s" % (result[:200] + ("…" if len(result) > 200 else "")))
    return result
