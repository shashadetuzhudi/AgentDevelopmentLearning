"""Responses 接口的对话循环（v3 / v4 / v5 / v6 共用）。

本模块只做三件事：发请求、跑工具、判断何时停。
**不认识会话，也不认识压缩**——"这一轮发什么"由调用方通过 view_fn 决定。

两个入口：
    run(...)         非流式：一次拿到完整响应
    run_stream(...)  流式：逐字打出来，最后仍返回完整结果

两者共用同一套工具分派（_dispatch），行为一致，只是显示方式不同。
审批闸门通过 approve 回调注入：返回 True 才执行，None 表示不拦。
"""

import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import calibration 
import context as _ctx                                          # noqa: E402
import tool_meta                                                # noqa: E402
from config import API_KEY, BASE_URL, MODEL, TIMEOUT            # noqa: E402
from sql_tool import sql_query                                 # noqa: E402
from tools import execute                                      # noqa: E402

MAX_ROUNDS = 5
INSTRUCTIONS = "需要算术或货币换算时必须调用工具，不要自己心算。回答里给出最终数值。"


def _estimate_input(payload, tools, instructions):
    """估输入 token：消息 + 工具声明 + 系统指令（实现在 common/context.py）。"""
    return _ctx.estimate_request(payload, tools, instructions)


def _retry(fn, attempts=3, base=1.0):
    """对 5xx / 429 / 超时做指数退避重试；4xx 不重试。"""
    import time as _t
    last = None
    for i in range(attempts):
        try:
            return fn()
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 401, 403, 404):
                raise
            if i == attempts - 1:
                raise
            _t.sleep(base * (2 ** i))
        except Exception as e:                      # 超时、连接重置
            last = e
            if i == attempts - 1:
                raise
            _t.sleep(base * (2 ** i))
    raise last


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


# ── 流式：SSE 解析 ──────────────────────────────────────────

def _iter_sse(resp):
    """把 SSE 流拆成 (event, data_dict)。"""
    event, buf = "", []
    for raw in resp:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if buf:
                try:
                    yield event, json.loads("\n".join(buf))
                except ValueError:
                    pass
            event, buf = "", []
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            buf.append(line[5:].strip())
        elif line.startswith(":"):
            continue                       # 心跳注释
    if buf:
        try:
            yield event, json.loads("\n".join(buf))
        except ValueError:
            pass


def stream_call(body, on_delta=None, on_event=None):
    """发起流式请求，返回与非流式同构的 data。

    文本增量通过 on_delta(text) 抛出；完整响应取自 response.completed 事件。
    若服务端不支持流式或事件缺失，由调用方决定是否回退。
    """
    payload = dict(body, stream=True)
    req = urllib.request.Request(
        BASE_URL + "/responses",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + API_KEY},
        method="POST",
    )
    final, items = None, {}
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        for event, data in _iter_sse(resp):
            if on_event:
                on_event(event, data)
            if event == "response.output_text.delta" or data.get("type") == "response.output_text.delta":
                delta = data.get("delta") or ""
                if delta and on_delta:
                    on_delta(delta)
            elif event == "response.output_item.done":
                item = data.get("item") or {}
                if item:
                    items[item.get("id") or len(items)] = item
            elif event == "response.completed":
                final = data.get("response") or {}
            elif event == "error":
                raise RuntimeError("流式错误：%s" % json.dumps(data, ensure_ascii=False)[:300])
    if final:
        return final
    if items:                              # 没有 completed，用 item.done 拼
        return {"output": list(items.values()), "usage": {}}
    raise RuntimeError("流式响应不完整（无 response.completed）")


# ── 工具分派（两个入口共用）─────────────────────────────────

def _plan_gate(output, plan_first=None):
    """计划先行：把本轮要执行的工具列出来，一次性确认。"""
    if not plan_first:
        return True
    calls = [o for o in output if o.get("type") in ("function_call", "custom_tool_call")]
    if not calls:
        return True
    print("\n  [计划] 本轮将执行 %d 个动作：" % len(calls))
    for i, c in enumerate(calls, 1):
        if c.get("type") == "custom_tool_call":
            print("    %d. sql_query(%s…)" % (i, str(c.get("input"))[:40]))
        else:
            print("    %d. %s(%s)" % (i, c.get("name"), str(c.get("arguments"))[:60]))
    if not sys.stdin.isatty():
        print("  非交互环境，已拒绝执行计划")
        return False
    try:
        return input("  执行这些动作？[y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False


def _dispatch(output, items, logs, approve, used=None, on_result=None):
    """执行本轮所有工具调用，把结果追加进 items。返回是否有工具调用。"""
    calls = [o for o in output if o.get("type") == "function_call"]
    customs = [o for o in output if o.get("type") == "custom_tool_call"]

    for item in output:                    # 托管工具：服务端已执行，只留痕
        if item.get("type") in ("web_search_call", "code_interpreter_call"):
            print("  [服务端已执行] %s" % item.get("type"))
            logs.raw("hosted", item)

    for item in customs:                   # 自由格式：input 是裸文本
        if used is not None:
            used.append({"name": "sql_query", "ok": True})
        sql = item.get("input") or ""
        if not _gated("sql_query", {"input": sql}, approve):
            items.append({"type": "custom_tool_call_output", "call_id": item.get("call_id"),
                          "output": "已被用户拒绝执行"})
            continue
        print("  [自由格式调用] %s" % sql)
        result = sql_query(sql)
        print("  [结果] %s" % result.replace("\n", " ⏎ "))
        logs.raw("tool", {"call": item, "result": result})
        logs.chat("工具", "```sql\n%s\n```\n→ `%s`" % (sql, result.replace("\n", " ⏎ ")))
        items.append({"type": "custom_tool_call_output",
                      "call_id": item.get("call_id"), "output": result})

    for item in calls:                     # 函数工具：参数是 JSON 字符串
        name = item.get("name")
        if used is not None:
            used.append({"name": name, "ok": True})
        try:
            args = json.loads(item.get("arguments") or "{}")
        except ValueError:
            args = {}
        if not _gated(name, args, approve):
            items.append({"type": "function_call_output", "call_id": item.get("call_id"),
                          "output": "已被用户拒绝执行，请不要重试，改为告知用户"})
            continue
        result = execute({"id": item.get("call_id"),
                          "function": {"name": name,
                                       "arguments": item.get("arguments") or "{}"}})
        if on_result:
            on_result(name, result)
        logs.raw("tool", {"call": item, "result": result})
        logs.chat("工具", "`%s(%s)` → `%s`" % (name, item.get("arguments"), result))
        items.append({"type": "function_call_output",
                      "call_id": item.get("call_id"), "output": result})

    return bool(calls or customs)


def _gated(name, args, approve):
    """审批闸门：只有 write/effect 级工具会被拦。"""
    if approve is None or not tool_meta.needs_confirm(name):
        return True
    return bool(approve(name, tool_meta.level(name), tool_meta.describe(name, args), args))


# ── 两个公开入口 ────────────────────────────────────────────

def run(items, question, logs, tools, view_fn=None,
        instructions=None, max_rounds=MAX_ROUNDS, approve=None, quiet=False,
        plan_first=False, on_result=None):
    """非流式：返回 {"ok", "input_tokens", "answer"}。"""
    items.append({"role": "user", "content": question})
    logs.chat("你", question)
    last_input, answer = 0, ""
    used = []

    for i in range(1, max_rounds + 2):
        final_only = i > max_rounds          # 最后一轮：只许回答，不许再调工具
        if final_only:
            print("\n  [收口] 工具轮次已用完，强制给出结论")
            items.append({"role": "user", "content": "（工具轮次已用完。请基于以上工具结果直接给出结论，不要再调用工具，也不要再说明「还需要查什么」。）"})
        payload = view_fn(items) if view_fn else items
        body = {"model": MODEL, "instructions": instructions or INSTRUCTIONS,
                "input": payload,
                "tools": [] if final_only else tools, "store": False}
        logs.raw("request", {"round": i, "body": body})
        try:
            data = _retry(lambda: post(body))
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
        calibration.record(_estimate_input(payload, tools, instructions or INSTRUCTIONS),
                           last_input)
        output = data.get("output") or []
        items.extend(output)

        if final_only:
            answer = output_text(data) or "(收口轮未给出文本)"
            print("\nQwen: %s" % answer)
            logs.chat("Qwen", answer)
            print("[tokens] %s" % logs.total_line())
            return {"ok": True, "input_tokens": last_input, "answer": answer, "tools": used}

        if not _plan_gate(output, plan_first):
            print("  计划被拒绝，本轮停止")
            return {"ok": False, "input_tokens": last_input, "answer": answer,
                    "tools": used, "rejected": True}

        if _dispatch(output, items, logs, approve, used, on_result):
            continue
        answer = output_text(data) or "(空)"
        if not quiet:
            print("\nQwen: %s" % answer)
        logs.chat("Qwen", answer)
        print("[tokens] %s" % logs.total_line())
        return {"ok": True, "input_tokens": last_input, "answer": answer, "tools": used}

    print("\n到达 %d 轮上限。" % max_rounds)
    return {"ok": False, "input_tokens": last_input, "answer": answer, "tools": used}


def run_stream(items, question, logs, tools, view_fn=None,
               instructions=None, max_rounds=MAX_ROUNDS, approve=None,
               on_token=None, budget=None, on_event=None, plan_first=False,
               on_result=None):
    """流式：边收边打。budget(payload) -> (ok, 说明) 由调用方注入。"""
    items.append({"role": "user", "content": question})
    logs.chat("你", question)
    last_input, answer = 0, ""
    used = []
    started = {"v": False}

    for i in range(1, max_rounds + 2):
        final_only = i > max_rounds          # 最后一轮：只许回答，不许再调工具
        if final_only:
            print("\n  [收口] 工具轮次已用完，强制给出结论")
            items.append({"role": "user", "content": "（工具轮次已用完。请基于以上工具结果直接给出结论，不要再调用工具，也不要再说明「还需要查什么」。）"})
        payload = view_fn(items) if view_fn else items
        if budget is not None:
            ok, why = budget(payload)
            if not ok:
                print("\n[预算] %s" % why)
                items.pop()                 # 预算未放行：不要把这条提问留在历史里
                return {"ok": False, "input_tokens": last_input, "answer": answer, "budget": why}
        body = {"model": MODEL, "instructions": instructions or INSTRUCTIONS,
                "input": payload, "tools": [] if final_only else tools, "store": False}
        logs.raw("request", {"round": i, "body": body})

        printed = {"n": 0}

        def _on_delta(text):
            printed["n"] += 1
            if not started["v"]:                 # 真正有文本才打前缀
                print("\nQwen: ", end="", flush=True)
                started["v"] = True
            print(text, end="", flush=True)
            if on_token:
                on_token(text)

        def _on_event(event, data):
            if on_event:
                on_event(event, data)

        try:
            data = _retry(lambda: stream_call(body, _on_delta, on_event=_on_event))
        except Exception as e:
            print("\n流式失败（%s），回退非流式" % e)
            try:
                data = _retry(lambda: post(body))
            except Exception as e2:
                print("请求失败：%s" % e2)
                items.pop()
                return {"ok": False, "input_tokens": last_input, "answer": ""}

        logs.raw("response", {"round": i, "response": data})
        logs.add(data.get("usage") or {})
        last_input = int((data.get("usage") or {}).get("input_tokens") or 0) or last_input
        calibration.record(_estimate_input(payload, tools, instructions or INSTRUCTIONS),
                           last_input)
        output = data.get("output") or []
        items.extend(output)

        if printed["n"]:
            print()                        # 文本已流式打出，补一个换行
            started["v"] = False           # 下一轮重新判断是否要打前缀

        if final_only:
            answer = output_text(data) or "(收口轮未给出文本)"
            print("\nQwen: %s" % answer)
            logs.chat("Qwen", answer)
            print("[tokens] %s" % logs.total_line())
            return {"ok": True, "input_tokens": last_input, "answer": answer, "tools": used}

        if not _plan_gate(output, plan_first):
            print("  计划被拒绝，本轮停止")
            return {"ok": False, "input_tokens": last_input, "answer": answer,
                    "tools": used, "rejected": True}

        if _dispatch(output, items, logs, approve, used, on_result):
            continue
        answer = output_text(data) or "(空)"
        if not printed["n"]:
            print("\nQwen: %s" % answer)
        logs.chat("Qwen", answer)
        print("[tokens] %s" % logs.total_line())
        return {"ok": True, "input_tokens": last_input, "answer": answer, "tools": used}

    print("\n到达 %d 轮上限。" % max_rounds)
    return {"ok": False, "input_tokens": last_input, "answer": answer, "tools": used}


def summarize_items(items):
    """给会话生成一句摘要（v4/v5/v6 用）。"""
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