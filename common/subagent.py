"""子 agent：把一件具体的活交给独立上下文去干。

为什么要子 agent：
    主对话要一路背着自己的历史（压缩摘要、焦点、工具结果），
    再让它顺手去查三种数据，上下文会被撑爆，也容易串味。
    把"查机票""查天气""查酒店"拆成独立任务，各自只用最小工具集，
    主进程只拿回结论。

设计要点：
    1. **上下文隔离**：子 agent 从空 items 开始，不带主对话历史
    2. **工具最小化**：每个子 agent 只挂自己需要的工具，减少误选
    3. **可并行**：多个子任务用线程池同时跑（都是 I/O 等待）
    4. **结果结构化**：返回 {agent, ok, answer, tools, tokens}，主 agent 好拼接
    5. **有轮次上限**：子 agent 默认 3 轮，防止一个子任务吃掉全局预算
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import providers.registry as data_source
import travel_tools
import trip_tools

# 子 agent 规格：名字 → (工具集, 指令, 最大轮次)
SPECS = {
    "flight": {
        "label": "航班子 agent",
        "tools": ["find_flights"],
        "max_rounds": 3,
        "instructions": (
            "你是航班查询专员。只做一件事：根据任务描述查航班，然后给出结论。\n"
            "规则：\n"
            "  · 任务里给了日期就一定要传 date；给了返程就传 return_date\n"
            "  · 城市用中文名即可，内部会转机场代码\n"
            "  · 返回里 price_known=false 表示没有公开报价，不要编价格\n"
            "  · 如果 status=collecting，直接说明「正在采集，稍后再查」，不要假装有数据\n"
            "  · 不要查天气、酒店、汇率——那不是你的职责\n"
            "输出：航班号、航司、起降时间、时长、价格（或「无报价」）、快照日期。"
        ),
    },
    "weather": {
        "label": "天气子 agent",
        "tools": ["get_weather"],
        "max_rounds": 3,
        "instructions": (
            "你是天气查询专员。只查天气，不做行程建议以外的发挥。\n"
            "规则：\n"
            "  · 需要连续多天就传 days，不要一天一天反复调\n"
            "  · 返回 source=error 表示超出预报范围或查不到，如实说明，不要编造\n"
            "输出：日期、天气、温度区间、降水概率，并注明是预报不是实测。"
        ),
    },
    "hotel": {
        "label": "酒店子 agent",
        "tools": ["get_hotel_prices"],
        "max_rounds": 3,
        "instructions": (
            "你是酒店查询专员。只查住宿价格。\n"
            "规则：\n"
            "  · 任务里给了入住/退房日期就传 check_in / check_out\n"
            "  · 返回的是具体酒店（可能含青旅、民宿），不是房型理论价\n"
            "  · status=collecting 表示正在采集，如实说明\n"
            "输出：酒店名、价格与币种、评分、地址；并说明价格是区间合计还是每晚。"
        ),
    },
    "trip": {
        "label": "行程档案子 agent",
        "tools": ["trip_query", "trip_detail"],
        "max_rounds": 3,
        "instructions": (
            "你是行程档案专员。只查用户自己的差旅库（历史行程、预订、变更）。\n"
            "规则：\n"
            "  · 计数类问题直接用返回里的 found / by_status，不要自己数数组\n"
            "  · 只查用户行程，不要查天气/航班/酒店的外部数据\n"
            "输出：结论 + 关键字段（日期、城市、状态、金额）。"
        ),
    },
}

class _SilentLogs:
    """子 agent 默认不写会话日志；需要记录时由调用方传真实 Logs。"""

    def __getattr__(self, name):
        return lambda *a, **k: None


VERBOSE = True          # 是否打印子 agent 的执行过程（想看效果就开着）
_LOCK = threading.Lock()
_STATS = {"calls": 0, "tokens": 0, "failures": 0}


def names():
    return sorted(SPECS)


def describe():
    return {name: {"label": spec["label"], "tools": spec["tools"],
                   "max_rounds": spec["max_rounds"]}
            for name, spec in SPECS.items()}


def _tools_for(name):
    """从全量工具声明里挑出子 agent 需要的那些。"""
    wanted = set(SPECS[name]["tools"])
    out = []
    for decl in (travel_tools.TOOLS + trip_tools.TOOLS):
        fn = decl.get("function") or decl      # 兼容扁平与嵌套两种声明
        if fn.get("name") in wanted:
            out.append(decl)
    return out


def run(name, task, logs=None, stream=False):
    """跑一个子 agent，返回结构化结果。失败不抛，返回 ok=False。"""
    import responses_loop

    spec = SPECS.get(name)
    if not spec:
        return {"agent": name, "ok": False, "error": "未知子 agent：%s（可用：%s）"
                % (name, "、".join(names()))}

    tools = _tools_for(name)
    if not tools:
        return {"agent": name, "ok": False, "error": "子 agent 没有可用工具"}

    logs = logs or _SilentLogs()
    items = []                       # 上下文隔离：从空历史开始
    result = {"agent": name, "label": spec["label"]}
    started = time.time()
    if VERBOSE:
        print("  ┌─ 子agent[%s] 启动 · 任务：%s" % (name, str(task)[:52]))

    try:
        out = responses_loop.run(
            items, str(task), logs, tools,
            instructions=spec["instructions"],
            max_rounds=spec["max_rounds"],
            quiet=True, approve=None,
            on_result=None)
        answer = (out.get("answer") or "").strip()
        result.update({
            "ok": bool(answer),
            "answer": answer[:1200],
            "tools_used": [t.get("name") for t in out.get("tools") or []],
            "input_tokens": out.get("input_tokens") or 0,
        })
    except Exception as e:
        result.update({"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160])})

    elapsed = time.time() - started
    result["seconds"] = round(elapsed, 1)
    if VERBOSE:
        used = result.get("tools_used") or []
        if result.get("ok"):
            print("  ├─ 子agent[%s] 完成 · %d 次工具 · %s tokens · %.1fs"
                  % (name, len(used), result.get("input_tokens") or 0, elapsed))
        else:
            print("  ├─ 子agent[%s] 失败 · %s" % (name, str(result.get("error"))[:60]))

    with _LOCK:
        _STATS["calls"] += 1
        _STATS["tokens"] += int(result.get("input_tokens") or 0)
        if not result.get("ok"):
            _STATS["failures"] += 1
    return result


def run_many(tasks, logs=None, max_parallel=4):
    """并行跑多个子任务。tasks = [{"agent": "flight", "task": "..."}]"""
    prepared = []
    for item in tasks or []:
        if isinstance(item, str):
            prepared.append({"agent": "trip", "task": item})
        elif isinstance(item, dict):
            prepared.append({"agent": item.get("agent") or "trip",
                             "task": item.get("task") or item.get("query") or ""})
    prepared = [p for p in prepared if p["task"]]
    if not prepared:
        return {"ok": False, "error": "没有可执行的任务"}

    if VERBOSE:
        print("  ◆ 并行派发 %d 个子任务：%s" % (
            len(prepared), "、".join(p["agent"] for p in prepared)))

    results = [None] * len(prepared)
    with ThreadPoolExecutor(max_workers=max(1, min(max_parallel, len(prepared)))) as pool:
        futures = {pool.submit(run, p["agent"], p["task"], logs): i
                   for i, p in enumerate(prepared)}
        for future in as_completed(futures):
            idx = futures[future]
            try:
                results[idx] = future.result()
            except Exception as e:
                results[idx] = {"agent": prepared[idx]["agent"], "ok": False,
                                "error": str(e)[:160]}

    if VERBOSE:
        done = [r for r in results if r and r.get("ok")]
        total = sum(int((r or {}).get("input_tokens") or 0) for r in results)
        print("  ◆ 全部返回：%d/%d 成功 · 合计 %s tokens" % (
            len(done), len(results), total))

    return {"ok": any(r and r.get("ok") for r in results),
            "count": len(results), "results": results}


def stats():
    with _LOCK:
        return dict(_STATS)