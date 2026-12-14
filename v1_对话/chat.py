"""最小的 Qwen 对话。零第三方依赖，只做一件事：发消息、收回话。

用法：
    python chat.py              进入对话（/exit 退出）
    python chat.py 你好          只问一句，答完就退出
"""

import configparser
import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

cfg = configparser.ConfigParser()
cfg.read(os.path.join(HERE, "..", "config.ini"), encoding="utf-8")   # 配置在上一级目录

BASE_URL = cfg.get("qwen", "base_url").rstrip("/")
MODEL = cfg.get("qwen", "model")
API_KEY = (cfg.get("qwen", "api_key", fallback="").strip()
           or os.environ.get("QWEN_API_KEY", "").strip())
TIMEOUT = cfg.getint("qwen", "timeout", fallback=120)


def ask(messages):
    """发一次 /chat/completions，返回模型回答的文本。"""
    req = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=json.dumps({"model": MODEL, "messages": messages},
                        ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + API_KEY,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def turn(messages, question):
    """问一句：问题和回答都记进 messages；出错只打印，不抛出。返回是否成功。"""
    messages.append({"role": "user", "content": question})
    try:
        answer = ask(messages)
    except urllib.error.HTTPError as e:
        messages.pop()
        print("请求失败：HTTP %s\n%s" % (e.code, e.read().decode("utf-8", "replace")[:400]))
        return False
    except Exception as e:          # 断网、超时、返回结构不对，都走这里
        messages.pop()
        print("请求失败：%s" % e)
        return False
    messages.append({"role": "assistant", "content": answer})
    print("\nQwen: %s" % answer)
    return True


def main():
    if not API_KEY:
        print("还没填 API key。")
        print("  打开 config.ini，在 [qwen] 的 api_key = 后面填上（sk- 开头），保存后重跑。")
        print("  或者设环境变量：set QWEN_API_KEY=sk-xxx")
        return 1

    messages = []

    # 带参数：问一句就走
    if len(sys.argv) > 1:
        return 0 if turn(messages, " ".join(sys.argv[1:]).strip()) else 1

    # 不带参数：进入对话，历史只在内存里
    print("模型：%s  %s" % (MODEL, BASE_URL))
    print("输入问题回车发送；/exit 退出。")
    while True:
        try:
            question = input("\n你: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if question in ("/exit", "/quit"):
            return 0
        if question:
            turn(messages, question)


if __name__ == "__main__":
    sys.exit(main())