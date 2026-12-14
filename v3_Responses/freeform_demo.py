"""v3 附加演示：自由格式工具（custom tool / freeform）。

和 chat.py 的区别只在一处：
    function 工具  → 模型回 JSON 字符串，你 json.loads 之后按 schema 用
    custom 工具    → 模型回**原始文本**，没有 schema、没有 JSON，原文直接给你

这里拿"模型写 SQL，我们执行"举例：内置一张 revenue 表，模型要查什么就写什么 SQL。
代码在 sqlite 里跑，只放行 SELECT / WITH，一次一条，最多 20 行。

用法：
    python freeform_demo.py
    python freeform_demo.py "revenue 表里美元的收入一共多少"

不改 chat.py，这是个独立脚本。
"""

import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))          # 共用模块

from config import API_KEY, BASE_URL, MODEL, TIMEOUT            # noqa: E402
from logs import Logs                                          # noqa: E402
from sql_tool import SQL_TOOL, sql_query                       # noqa: E402

MAX_ROUNDS = 5

INSTRUCTIONS = "需要用数据时调用 sql_query 工具查，不要凭记忆编数字。"

# 工具本体在 sql_tool.py，chat.py 也用同一份，避免两处实现漂移
TOOLS = [SQL_TOOL]


# ═══════════════════════════════════════════════════════════════
#  Responses API 往返
# ═══════════════════════════════════════════════════════════════

def post(items):
    body = {"model": MODEL, "instructions": INSTRUCTIONS, "input": items,
            "tools": TOOLS, "store": False}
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


def run(items, question, logs):
    items.append({"role": "user", "content": question})
    logs.chat("你", question)

    for i in range(1, MAX_ROUNDS + 1):
        logs.raw("request", {"round": i, "input": items, "tools": TOOLS})
        try:
            data = post(items)
        except urllib.error.HTTPError as e:
            print("请求失败：HTTP %s\n%s" % (e.code, e.read().decode("utf-8", "replace")[:400]))
            items.pop()
            return False
        except Exception as e:
            print("请求失败：%s" % e)
            items.pop()
            return False

        logs.raw("response", {"round": i, "response": data})
        logs.add(data.get("usage") or {})
        output = data.get("output") or []
        items.extend(output)

        # 自由格式的调用项是 custom_tool_call，不是 function_call
        calls = [o for o in output if o.get("type") == "custom_tool_call"]
        if not calls:
            answer = output_text(data) or "(空)"
            print("\nQwen: %s" % answer)
            logs.chat("Qwen", answer)
            print("[tokens] %s" % logs.total_line())
            return True

        for item in calls:
            raw_input = item.get("input")          # ← 裸文本，不是 JSON
            print("  [自由格式调用] %s" % raw_input)
            result = sql_query(raw_input)
            print("  [结果] %s" % result.replace("\n", " ⏎ "))
            logs.raw("tool", {"call": item, "result": result})
            logs.chat("工具", "```sql\n%s\n```\n结果：\n```\n%s\n```" % (raw_input, result))
            items.append({"type": "custom_tool_call_output",
                          "call_id": item.get("call_id"),
                          "output": result})

    print("\n到达 %d 轮上限。" % MAX_ROUNDS)
    return False


def main():
    if not API_KEY:
        print("还没填 API key：打开上一级的 config.ini，填 [qwen] 的 api_key，或设 QWEN_API_KEY。")
        return 1

    logs = Logs(tag="freeform", log_dir=os.path.join(HERE, "logs"))
    items = []

    if len(sys.argv) > 1:
        ok = run(items, " ".join(sys.argv[1:]).strip(), logs)
        print("日志：%s" % logs.chat_path)
        return 0 if ok else 1

    print("自由格式工具演示：模型写 SQL，本地 sqlite 执行")
    print("表：revenue(quarter, amount, currency)，4 行")
    print("输入问题回车发送；/exit 退出。")
    while True:
        try:
            question = input("\n你: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question in ("/exit", "/quit"):
            break
        if question:
            run(items, question, logs)

    print("\n本次会话：[tokens] %s" % logs.total_line())
    return 0


if __name__ == "__main__":
    sys.exit(main())