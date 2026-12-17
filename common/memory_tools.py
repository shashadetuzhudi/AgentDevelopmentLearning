"""记忆工具：把 memory.recall 包装成模型可调用的工具。

只读（read 级）：查历史不会产生副作用，不需要审批。

**为什么不默认注入**：新会话默认零注入，模型需要时才调一次。
这样成本从"每轮几百 token"变成"用到才付"。
"""

import json

import memory

MAX_RESULT_CHARS = 2000


def _recall(args):
    out = json.dumps(
        memory.recall(args.get("query") or "",
                      workspace=args.get("workspace") or None,
                      k=int(args.get("k") or 3)),
        ensure_ascii=False)
    if len(out) > MAX_RESULT_CHARS:      # 兜底：任何情况下都不让一条结果吃爆上下文
        out = out[:MAX_RESULT_CHARS] + '…（已截断）'
    return out


FUNCS = {"recall": _recall}

TOOLS = [
    {
        "type": "function",
        "name": "recall",
        "description": (
            "检索过去会话里的相关内容（跨会话记忆）。返回命中会话的摘要 + 原始对话片段。\n"
            "什么时候用：用户提到『上次』『之前那份』『我们聊过的』，或需要旧会话里的具体数字、结论、"
            "约定时。\n"
            "什么时候别用：当前会话里已经有答案时不要查；用户问的是新问题、与历史无关时不要查。\n"
            "调用纪律：**一次提问最多调 2 次**。换一个关键词重试一次仍没找到，就明确告诉用户没找到，不要再换词反复检索——每次检索都会占掉一轮工具预算。\n"
            "注意：返回的是历史原文，可能与当前问题无关，引用前先核对是否真的相关。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要检索的关键词或一句话，尽量具体"},
                "workspace": {"type": "string",
                              "description": "限定工作区；不填则只查当前工作区"},
                "k": {"type": "integer", "description": "返回几个会话，默认 3"},
            },
            "required": ["query"],
        },
    },
]