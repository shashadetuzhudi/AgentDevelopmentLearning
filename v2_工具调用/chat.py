"""v2 入口：交互对话（Chat Completions）。

    chat.py        入口（这个文件）
    agent.py       会话记录 + 上下文投影 + 循环
    ../common/     工具定义、日志、配置（与 v3 共用）

用法：
    python chat.py
    python chat.py 100美元是多少人民币
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))          # 共用模块

from agent import API_KEY, BASE_URL, MODEL, Session, run_task   # noqa: E402
from logs import Logs                                          # noqa: E402


def main():
    if not API_KEY:
        print("还没填 API key：打开上一级的 config.ini，填 [qwen] 的 api_key，或设 QWEN_API_KEY。")
        return 1

    logs = Logs(log_dir=os.path.join(HERE, "logs"))   # 自己的日志目录，不落在 common
    session = Session(logs)

    # 带参数：问一句就走
    if len(sys.argv) > 1:
        session.add_turn(" ".join(sys.argv[1:]).strip())
        ok = run_task(session)["answer"] is not None
        print("日志：%s" % logs.chat_path)
        return 0 if ok else 1

    # 不带参数：进入对话，历史只在内存里
    print("模型：%s  %s" % (MODEL, BASE_URL))
    print("工具：calculate、convert_currency")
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
            session.add_turn(question)
            run_task(session)

    print("\n本次会话：[tokens] %s" % logs.total_line())
    print("对话日志：%s" % logs.chat_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())