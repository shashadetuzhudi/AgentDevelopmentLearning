"""Responses 接口的对话循环（v3 / v4 / v5 共用）。

本模块只做三件事：发请求、跑工具、判断何时停。
**不认识会话，也不认识压缩**——"这一轮发什么"由调用方通过 view_fn 决定：

    view_fn(items) -> list      # 缺省直接发全量 items

因此三个入口的差异全部收敛到调用参数上：
    v3  全量工具、全量历史
    v4  全量工具、全量历史（会话能力在入口层）
    v5  检索后的工具、投影后的历史（view_fn）
"""

import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from config import API_KEY, BASE_URL, MODEL, TIMEOUT            # noqa: E402
from sql_tool import sql_query                                 # noqa: E402
from tools import execute                                      # noqa: E402

MAX_ROUNDS = 5
INSTRUCTIONS = "需要算术或货币换算时必须调用工具，不要自己心算。回答里给出最终数值。"


def post(body):
    req = urllib.request.Request(
        BASE_URL + "/responses",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + API_KEY},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def output_text(data):
    for item in data.get("output") or []:
        if item.get("type") == "message":
            return "".join(c.get("text", "") for c in item.get("content") or []
                           if c.get("type") == "output_text")
    return ""


def run(items, question, logs, tools, view_fn=None,
        instructions=None, max_rounds=MAX_ROUNDS, quiet_tools=False):
    """跑一轮。返回 {"ok", "input_tokens", "answer"}。

    items 始终是**全量记录**，只追加；发出去的可能是 view_fn 算出的投影。
    """
    items.append({"role": "user", "content": question})
    logs.chat("你", question)
    last_input, answer = 0, ""

    for i in range(1, max_rounds + 1):
        payload = view_fn(items) if view_fn else items
        body = {"model": MODEL, "instructions": instructions or INSTRUCTIONS,
                "input": payload, "tools": tools, "store": False}
        logs.raw("request", {"round": i, "body": body})
        try:
            data = post(body)
        except urllib.error.HTTPError as e:
            print("请求失败：HTTP %s\n%s" % (e.code, e.read().decode("utf-8", "replace")[:400]))
            items.pop()
            return {"ok": False, "input_tokens": last_input, "answer": ""}
        except Exception as e:
            print("请求失败：%s" % e)
            items.pop()
            return {"ok": False, "input_tokens": last_input, "answer": ""}

        logs.raw("response", {"round": i, "response": data})
        logs.add(data.get("usage") or {})
        last_input = int((data.get("usage") or {}).get("input_tokens") or 0) or last_input
        output = data.get("output") or []
        items.extend(output)

        for item in output:                       # 托管工具：服务端已执行，只留痕
            if item.get("type") in ("web_search_call", "code_interpreter_call"):
                print("  [服务端已执行] %s" % item.get("type"))
                logs.raw("hosted", item)

        calls = [o for o in output if o.get("type") == "function_call"]
        customs = [o for o in output if o.get("type") == "custom_tool_call"]
        if not calls and not customs:
            answer = output_text(data) or "(空)"
            print("\nQwen: %s" % answer)
            logs.chat("Qwen", answer)
            print("[tokens] %s" % logs.total_line())
            return {"ok": True, "input_tokens": last_input, "answer": answer}

        for item in customs:                      # 自由格式：input 是裸文本
            sql = item.get("input") or ""
            print("  [自由格式调用] %s" % sql)
            result = sql_query(sql)
            print("  [结果] %s" % result.replace("\n", " ⏎ "))
            logs.raw("tool", {"call": item, "result": result})
            logs.chat("工具", "```sql\n%s\n```\n→ `%s`" % (sql, result.replace("\n", " ⏎ ")))
            items.append({"type": "custom_tool_call_output",
                          "call_id": item.get("call_id"), "output": result})

        for item in calls:                        # 函数工具：参数是 JSON 字符串
            result = execute({"id": item.get("call_id"),
                              "function": {"name": item.get("name"),
                                           "arguments": item.get("arguments") or "{}"}})
            logs.raw("tool", {"call": item, "result": result})
            logs.chat("工具", "`%s(%s)` → `%s`" % (
                item.get("name"), item.get("arguments"), result))
            items.append({"type": "function_call_output",
                          "call_id": item.get("call_id"), "output": result})

    print("\n到达 %d 轮上限。" % max_rounds)
    return {"ok": False, "input_tokens": last_input, "answer": answer}


def summarize_items(items):
    """给会话生成一句摘要（v4/v5 用）。只喂首末各两条 + 最后一句回复。"""
    qs = [str(i.get("content") or "").replace("\n", " ")
          for i in items if i.get("role") == "user"]
    if not qs:
        return ""
    sample = "\n".join(qs[:2] + qs[-2:])
    for i in reversed(items):
        if i.get("type") == "message":
            last = output_text({"output": [i]})
            if last:
                sample += "\n最后一句回复：" + last[:300]
                break
    data = post({
        "model": MODEL,
        "instructions": "用不超过 30 个汉字概括这段对话的主题与结论。只输出概括本身，不要解释。",
        "input": [{"role": "user", "content": sample[:1500]}],
        "store": False,
    })
    return (output_text(data) or "").strip()[:60]