"""v3：对话 + 工具，改用 Responses API。

和 v2 的差别只在接口形态：

    v2  /chat/completions   tools 里套一层 "function"，模型回 tool_calls
    v3  /responses          tools 是扁平的，模型回的是一串 output items：
                            reasoning / message / function_call / …

    function_call 仍然由我们本地执行（tools.execute），执行完以
    function_call_output 交回去。将来想加托管工具（web_search 等），
    只要在 RESP_TOOLS 里加 {"type": "web_search"}，本地循环一行不用改。

复用 v2 的 tools.py 与 logs.py，不复制。
用法：
    python chat.py
    python chat.py 100美元是多少人民币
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
from tools import TOOLS, execute                               # noqa: E402

MAX_ROUNDS = 5
INSTRUCTIONS = "需要算术或货币换算时必须调用工具，不要自己心算。回答里给出最终数值。"

# v2 的工具定义是 Chat Completions 形状（function 里再套一层），
# Responses 要扁平的，这里就地转一下，工具本体不用改。
RESP_TOOLS = [dict(type="function", **spec["function"]) for spec in TOOLS]
RESP_TOOLS.append(SQL_TOOL)          # 自由格式工具：模型回裸文本，不是 JSON
RESP_TOOLS += [{"type": "web_search"}]


def post_responses(items):
    """发一次 /responses，返回整个响应体。无状态模式：每次都带全量 input。"""
    body = {
        "model": MODEL,
        "instructions": INSTRUCTIONS,
        "input": items,
        "tools": RESP_TOOLS,
        "store": False,          # 不让服务端存历史，状态只在我们这边
    }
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
    """从 output items 里取出最终回答的文本。"""
    for item in data.get("output") or []:
        if item.get("type") == "message":
            return "".join(c.get("text", "") for c in item.get("content") or []
                           if c.get("type") == "output_text")
    return ""


def run_tool(item):
    """把 Responses 的 function_call 转成 v2 的 tool_calls 形状，交给 execute。"""
    return execute({
        "id": item.get("call_id"),
        "function": {"name": item.get("name"), "arguments": item.get("arguments") or "{}"},
    })


def run(items, question, logs):
    """一问一答，最多 MAX_ROUNDS 轮。items 原地增长，就是这段对话的全部记录。"""
    items.append({"role": "user", "content": question})
    logs.chat("你", question)

    for i in range(1, MAX_ROUNDS + 1):
        logs.raw("request", {"round": i, "body": {"model": MODEL, "input": items,
                                                  "tools": RESP_TOOLS}})
        try:
            data = post_responses(items)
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
        items.extend(output)                       # 服务端给的 items 原样记进对话
        if data.get("tool_usage"):                 # 托管工具用量的口子，先记不处理
            logs.raw("tool_usage", data["tool_usage"])

        calls = [o for o in output if o.get("type") == "function_call"]
        customs = [o for o in output if o.get("type") == "custom_tool_call"]

        for item in output:                        # 托管工具服务端已执行，只留痕
            if item.get("type") in ("web_search_call", "code_interpreter_call"):
                print("  [服务端已执行] %s" % item.get("type"))
                logs.raw("hosted", item)

        if not calls and not customs:              # 两种都没要 → 这就是答案
            answer = output_text(data) or "(空)"
            print("\nQwen: %s" % answer)
            logs.chat("Qwen", answer)
            print("[tokens] %s" % logs.total_line())
            logs.chat("tokens", logs.total_line())
            return True

        for item in customs:                       # 自由格式：input 是裸文本
            sql = item.get("input") or ""
            print("  [自由格式调用] %s" % sql)
            result = sql_query(sql)
            print("  [结果] %s" % result.replace("\n", " ⏎ "))
            logs.raw("tool", {"call": item, "result": result})
            logs.chat("工具", "```sql\n%s\n```\n→ `%s`" % (sql, result.replace("\n", " ⏎ ")))
            items.append({"type": "custom_tool_call_output",
                          "call_id": item.get("call_id"),
                          "output": result})

        for item in calls:                         # 函数工具：参数是 JSON 字符串
            result = run_tool(item)
            logs.raw("tool", {"call": item, "result": result})
            logs.chat("工具", "`%s(%s)` → `%s`" % (
                item.get("name"), item.get("arguments"), result))
            items.append({"type": "function_call_output",
                          "call_id": item.get("call_id"),
                          "output": result})

    print("\n到达 %d 轮上限。" % MAX_ROUNDS)
    return False


def main():
    if not API_KEY:
        print("还没填 API key：打开上一级的 config.ini，填 [qwen] 的 api_key，或设 QWEN_API_KEY。")
        return 1

    logs = Logs(tag="v3", log_dir=os.path.join(HERE, "logs"))   # 自己的日志目录，不落在 v2
    items = []

    if len(sys.argv) > 1:                          # 带参数：问一句就走
        ok = run(items, " ".join(sys.argv[1:]).strip(), logs)
        print("日志：%s" % logs.chat_path)
        return 0 if ok else 1

    print("接口：%s/responses" % BASE_URL)
    print("模型：%s" % MODEL)
    print("日志：%s" % os.path.dirname(logs.chat_path))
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
    print("对话日志：%s" % logs.chat_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())