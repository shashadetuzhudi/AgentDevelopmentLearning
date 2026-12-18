"""委派工具：主 agent 用它把活交给子 agent。

为什么是一个工具而不是多个：
    工具越多，模型越容易选错。给它一个 `delegate`，参数里说明"要谁干什么"，
    它就能一次派出多个子任务并行执行。
"""

import ast
import json

import subagent


def delegate(args):
    """把若干子任务交给子 agent，返回各自的结论。"""
    tasks = args.get("tasks")
    if isinstance(tasks, str):
        # 模型有时把 tasks 序列化成字符串：JSON 与 Python repr 都要能接
        parsed = None
        for parser in (json.loads, ast.literal_eval):
            try:
                parsed = parser(tasks)
                break
            except (ValueError, SyntaxError):
                continue
        tasks = parsed if parsed is not None else [
            {"agent": args.get("agent") or "trip", "task": tasks}]
    if isinstance(tasks, dict):
        tasks = [tasks]
    if not tasks:
        single = args.get("task") or args.get("query")
        if not single:
            return {"ok": False, "error": "需要 tasks（子任务列表）"}
        tasks = [{"agent": args.get("agent") or "trip", "task": single}]

    cleaned = []
    for item in tasks:
        if not isinstance(item, dict):
            continue
        name = str(item.get("agent") or "").strip()
        text = str(item.get("task") or "").strip()
        if not text:
            continue
        cleaned.append({"agent": name or "trip", "task": text})

    if not cleaned:
        return {"ok": False, "error": "tasks 里没有有效任务（需要 agent 与 task）"}

    unknown = [t["agent"] for t in cleaned if t["agent"] not in subagent.SPECS]
    if unknown:
        return {"ok": False,
                "error": "未知子 agent：%s。可用：%s" % (
                    "、".join(unknown), "、".join(subagent.names())),
                "available": subagent.describe()}

    out = subagent.run_many(cleaned)
    out["stats"] = subagent.stats()
    return out


FUNCS = {"delegate": delegate}

_DESC = (
    "把子任务交给专职子 agent 并行执行，主进程等它们的结果。\n"
    "什么时候用：用户一次问到多个方面（机票+天气+酒店），或某个方面需要多轮查询；"
    "把每件事拆成一条 task 交给对应 agent，比你自己一路查更快也更省主上下文。\n"
    "什么时候别用：能从已有结果直接回答的简单追问，不要为了用而用。\n"
    "可用 agent：\n"
    "  · flight  查航班（需要出发/到达城市、日期、返程）\n"
    "  · weather 查天气（城市、日期、天数）\n"
    "  · hotel   查酒店（城市、入住/退房）\n"
    "  · trip    查用户自己的行程档案（历史行程、预订、变更）\n"
    "每条 task 要写成完整、自足的一句话——子 agent 看不到主对话的历史。"
)

TOOLS = [
    {
        "type": "function",
        "name": "delegate",
        "description": _DESC,
        "parameters": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "description": "子任务列表，可一次派多个并行执行",
                    "items": {
                        "type": "object",
                        "properties": {
                            "agent": {"type": "string",
                                      "enum": ["flight", "weather", "hotel", "trip"],
                                      "description": "交给哪个子 agent"},
                            "task": {"type": "string",
                                     "description": "完整自足的任务描述，含城市、日期等全部参数"},
                        },
                        "required": ["agent", "task"],
                    },
                },
            },
            "required": ["tasks"],
        },
    },
]