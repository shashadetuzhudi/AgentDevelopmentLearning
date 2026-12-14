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
from responses_loop import run                                   # noqa: E402
from sql_tool import SQL_TOOL, sql_query                       # noqa: E402
from tools import TOOLS, execute                               # noqa: E402

MAX_ROUNDS = 5
INSTRUCTIONS = "需要算术或货币换算时必须调用工具，不要自己心算。回答里给出最终数值。"

# v2 的工具定义是 Chat Completions 形状（function 里再套一层），
# Responses 要扁平的，这里就地转一下，工具本体不用改。
RESP_TOOLS = [dict(type="function", **spec["function"]) for spec in TOOLS]
RESP_TOOLS.append(SQL_TOOL)          # 自由格式工具：模型回裸文本，不是 JSON


# 循环、HTTP 与工具分派统一在 common/responses_loop.py


def main():
    if not API_KEY:
        print("还没填 API key：打开上一级的 config.ini，填 [qwen] 的 api_key，或设 QWEN_API_KEY。")
        return 1

    logs = Logs(tag="v3", log_dir=os.path.join(HERE, "logs"))   # 自己的日志目录，不落在 v2
    items = []

    if len(sys.argv) > 1:                          # 带参数：问一句就走
        ok = run(items, " ".join(sys.argv[1:]).strip(), logs, RESP_TOOLS)["ok"]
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
            run(items, question, logs, RESP_TOOLS)

    print("\n本次会话：[tokens] %s" % logs.total_line())
    print("对话日志：%s" % logs.chat_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())