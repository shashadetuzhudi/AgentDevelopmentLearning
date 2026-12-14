"""Agent 核心：会话记录 + 上下文投影 + 单任务循环。

关键点：**每次请求的 messages 都是从会话记录现算出来的**（Session.messages）。
所以在它上面开个开关（ablations），就能做消融实验，循环本身一行不用改。

消融开关：
    "reasoning"      历史里去掉模型说过的话，只留 tool_calls
    "tools"          请求不带工具定义
    "observations"   保留调用记录，隐藏工具返回内容
    "history"        只留系统提示词 + 工具定义 + 当前这一问
"""

import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))          # 共用模块

from config import API_KEY, BASE_URL, MODEL, TIMEOUT            # noqa: E402
from tools import TOOLS, execute                               # noqa: E402

SYSTEM = "你是严谨的助手。需要算术或货币换算时必须调用工具，不要自己心算。回答里给出最终数值。"
MAX_ROUNDS = 5          # 一次提问最多几轮工具调用


def ask(messages, tools):
    """发一次请求，返回 (模型这一条 message, usage)。"""
    payload = {"model": MODEL, "messages": messages}
    if tools:
        payload["tools"] = tools
    req = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + API_KEY,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"], data.get("usage") or {}


class Session:
    """一问 + 它的若干轮工具调用 = 一个 turn。整个会话是一串 turn。"""

    def __init__(self, logs, ablations=()):
        self.logs = logs
        self.ablations = set(ablations)
        self.turns = []                 # [{"user": str, "rounds": [{"assistant": msg, "results": [...]}]}]

    def add_turn(self, text):
        self.turns.append({"user": text, "rounds": []})

    def add_round(self, assistant, results):
        self.turns[-1]["rounds"].append({"assistant": assistant, "results": results})

    def messages(self):
        """上下文投影：从完整记录算出这次要发的 messages。"""
        msgs = [{"role": "system", "content": SYSTEM}]

        if "history" in self.ablations:            # 只留 system + 当前这一问
            if self.turns:
                msgs.append({"role": "user", "content": self.turns[-1]["user"]})
            return msgs

        for turn in self.turns:
            msgs.append({"role": "user", "content": turn["user"]})
            for r in turn["rounds"]:
                assistant = dict(r["assistant"])
                if "reasoning" in self.ablations:
                    assistant["content"] = ""      # 只留 tool_calls，不留它说的话
                msgs.append(assistant)
                for res in r["results"]:
                    msgs.append({
                        "role": "tool",
                        "tool_call_id": res["call"]["id"],
                        "content": "" if "observations" in self.ablations else res["result"],
                    })
        return msgs

    def called(self):
        """这次会话里模型调过的工具名，按顺序。"""
        return [res["call"]["function"]["name"]
                for turn in self.turns for r in turn["rounds"] for res in r["results"]]


def run_task(session, max_rounds=MAX_ROUNDS, verbose=True):
    """跑当前这一问，最多 max_rounds 轮。返回 {rounds, answer, capped?}。"""
    tools = [] if "tools" in session.ablations else TOOLS

    for i in range(1, max_rounds + 1):
        messages = session.messages()
        session.logs.raw("request", {"round": i, "model": MODEL,
                                     "messages": messages, "tools": tools})
        try:
            msg, usage = ask(messages, tools)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:400]
            session.logs.raw("error", {"round": i, "code": e.code, "body": body})
            if verbose:
                print("  请求失败：HTTP %s %s" % (e.code, body[:160]))
            return {"rounds": i, "answer": None, "error": "HTTP %s" % e.code}
        except Exception as e:
            session.logs.raw("error", {"round": i, "body": str(e)})
            if verbose:
                print("  请求失败：%s" % e)
            return {"rounds": i, "answer": None, "error": str(e)}

        session.logs.raw("response", {"round": i, "message": msg, "usage": usage})
        session.logs.add(usage)

        calls = msg.get("tool_calls") or []
        if not calls:                                   # 没要工具 → 这就是答案
            answer = msg.get("content") or ""
            if verbose:
                print("\nQwen: %s" % answer)
                print("[tokens] %s" % session.logs.total_line())
            session.logs.chat("Qwen", answer)
            session.logs.chat("tokens", session.logs.total_line())
            return {"rounds": i, "answer": answer}

        results = []
        for call in calls:                              # 挨个执行，结果记进本轮
            result = execute(call)
            results.append({"call": call, "result": result})
            session.logs.raw("tool", {"call": call, "result": result})
            session.logs.chat("工具", "`%s(%s)` → `%s`" % (
                call["function"]["name"], call["function"]["arguments"], result))
        session.add_round(msg, results)

    if verbose:
        print("  到达 %d 轮上限。" % max_rounds)
    return {"rounds": max_rounds, "answer": None, "capped": True}