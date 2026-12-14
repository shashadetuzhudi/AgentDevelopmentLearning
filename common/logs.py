"""日志与 token 统计。

logs/raw_<时间>.jsonl   原始日志：每次请求/响应原文，一行一个 JSON
logs/chat_<时间>.md     对话日志：人能直接读的记录
"""

import json
import os
import time

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")


class Logs:
    def __init__(self, tag="", log_dir=None):
        # 默认落在 logs.py 自己旁边；别的版本想用自己的目录就传 log_dir
        self.log_dir = log_dir or LOG_DIR
        os.makedirs(self.log_dir, exist_ok=True)
        name = time.strftime("%Y%m%d_%H%M%S")
        if tag:
            name = "%s_%s" % (tag, name)      # 实验时每组一个前缀，互不覆盖
        self.raw_path = os.path.join(self.log_dir, "raw_%s.jsonl" % name)
        self.chat_path = os.path.join(self.log_dir, "chat_%s.md" % name)
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def raw(self, kind, data):
        """原始日志：追加一行 JSON。"""
        with open(self.raw_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(
                {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "data": data},
                ensure_ascii=False) + "\n")

    def chat(self, who, text):
        """对话日志：追加一段人能读的内容。"""
        with open(self.chat_path, "a", encoding="utf-8") as f:
            f.write("**%s**  \n%s\n\n" % (who, text))

    def add(self, usage):
        """累加一次调用的 token。兼容两种接口的字段名：
        Chat Completions 用 prompt/completion_tokens，Responses 用 input/output_tokens。"""
        usage = usage or {}
        self.calls += 1
        self.prompt_tokens += (usage.get("prompt_tokens")
                               or usage.get("input_tokens") or 0)
        self.completion_tokens += (usage.get("completion_tokens")
                                   or usage.get("output_tokens") or 0)

    def total_line(self):
        """一句汇总，直接能打印。"""
        return "输入 %d / 输出 %d / 合计 %d（%d 次调用）" % (
            self.prompt_tokens, self.completion_tokens,
            self.prompt_tokens + self.completion_tokens, self.calls)