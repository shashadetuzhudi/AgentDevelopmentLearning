"""工具的执行危险分级（本地元数据，不发给模型）。

为什么单独放：`danger` 是"我们要不要拦一下"的本地判断，
不属于协议字段，塞进 tools 声明里可能被服务端拒绝。
"""

# read   只读，可重复执行
# write  有副作用但可重复（覆盖写、upsert）
# effect 不可重复（发信、下单、删除、对外提交），必须人工确认
DANGER = {
    "write_file": "write",
    "sql_query": "read",
    "calculate": "read",
    "convert_currency": "read",
    "read_file": "read",
    "list_dir": "read",
    "system_info": "read",
    "recall": "read",
    "trip_query": "read",
    "trip_detail": "read",
    "focus_on": "read",
    "delegate": "read",     # 委派只读查询；子 agent 内部工具各自定级
    "search_docs": "read",
    "get_weather": "read",
    "web_search": "read",
    "find_flights": "read",
    "get_hotel_prices": "read",
    "send_email": "effect",
}

DEFAULT = "effect"        # 未登记即视为不可回滚：宁可多问一次，不可默认放行


def level(name):
    return DANGER.get(name, DEFAULT)


def needs_confirm(name):
    """是否需要在执行前确认：write 提示、effect 强制。"""
    return level(name) in ("write", "effect")


def describe(name, args):
    """给确认框用的一行人话说明。"""
    if name == "write_file":
        path = args.get("path", "?")
        content = str(args.get("content") or "")
        head = content[:80].replace("\n", " ⏎ ")
        return "写文件 %s（%d 字符）：%s" % (path, len(content), head)
    if name == "sql_query":
        return "执行 SQL：%s" % (args.get("input") or args.get("sql") or "")[:120]
    short = {k: (str(v)[:40] + "…" if len(str(v)) > 40 else v) for k, v in args.items()}
    return "%s %s" % (name, short)