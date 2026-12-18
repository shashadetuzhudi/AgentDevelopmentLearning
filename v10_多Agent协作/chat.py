"""v7：长期记忆（在 v6 基础上加跨会话 recall） —— 流式输出、工具审批闸门、预算硬约束。

相对 v5 的三处改动（都只动交互层，数据模型不变）：

    1. 流式输出   逐字打印，不再等整段返回
    2. 审批闸门   write 级工具询问、effect 级强制；非交互环境一律拒绝
    3. 预算硬约束 单次请求与整个会话都有上限，超了停住并说明

用法：
    python chat.py
    python chat.py --session work
    python chat.py --no-stream              本次关闭流式
    python chat.py --yes                    自动批准所有审批（谨慎）
    python chat.py --list / --help
"""

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))

import clock                                                    # noqa: E402
import context                                                  # noqa: E402
import file_tools                                              # noqa: E402
import render
import security                                                # noqa: E402
import tool_meta                                                # noqa: E402
import workspace                                               # noqa: E402
from config import (API_KEY, BASE_URL, BUDGET, CTX, MODEL, RAG,  # noqa: E402
                    TIMEOUT, UI)
from logs import Logs                                          # noqa: E402
from responses_loop import output_text, run, run_stream, summarize_items   # noqa: E402
from sql_tool import SQL_TOOL                                  # noqa: E402
from tools import TOOLS                                        # noqa: E402
import delegate_tools                                          # noqa: E402
import subagent                                                # noqa: E402

# 把 delegate 注册进执行器（只在本章生效，不污染旧版本）
import tools as _tools_mod                                     # noqa: E402
_tools_mod.FUNCS.update(delegate_tools.FUNCS)

# 保证工具索引覆盖 delegate：漏了它 check_sync 会一直报"未入索引"
import tool_rag as _tool_rag                                   # noqa: E402
try:
    _tool_rag.ensure([dict(type="function", **s["function"]) for s in TOOLS]
                     + delegate_tools.TOOLS)
except Exception:
    pass

from session_store import (SessionBusy, clean_name, copy_session, ensure_summary,   # noqa: E402
                           heartbeat, items_of, list_sessions, load_meta,
                           resolve_session, save_meta, sess_path, session_lock,
                           set_archived, set_summary, unique_name, unlock)

ALL_TOOLS = ([dict(type="function", **s["function"]) for s in TOOLS]
             + delegate_tools.TOOLS + [SQL_TOOL])

HELP = """v7 对话入口：v6 全部能力 + 跨会话记忆（recall 工具）

【对话】
  python chat.py                         新建会话并进入（时间戳命名）
  python chat.py --session <序号|名字>     接续已有会话
  python chat.py --session <名字> "问题"   一次性提问（跑完即退出）
  python chat.py --new [名字]             显式新建（重名自动加后缀）

【工作区】决定「能读写哪里」和「不可回滚操作要不要审批」
  python chat.py --workspaces            列出所有工作区：名字 / 模式 / 路径 / 预授权
  python chat.py --workspace rss ...     用 rss 工作区启动（可与 --session / --plan 组合）
  不写 --workspace 时，用 config.ini 里 [workspace] default 指定的那个

  新建一个工作区（三步，都是手工的）：
    1) 在 config.ini 追加一段：
         [workspace:myws]
         path = workspaces/myws            ; 相对项目根或绝对路径
         mode = workspace                  ; readonly | workspace | full
         rules = agent.md                  ; 规范文件名（相对 path）
         preauth =                         ; 允许自动执行的 effect 工具，逗号分隔
         quota_per_day = 0                 ; 预授权每日上限，0 = 不限
    2) 建目录 + 放规范：workspaces/myws/agent.md
       这份文件会被读进系统提示（≤4000 字），写清楚"本工作区做什么、有什么规矩"
    3) python chat.py --workspaces 确认出现，再 python chat.py --workspace myws

  三种模式：
    readonly   只读：任何写文件都拒绝（区内也不行）
    workspace  工作区内可写、免审批；区外要确认；effect 仍按 preauth 判定
    full       任意路径可写（风险自负），effect 仍按 preauth 判定

【差旅库】
  python chat.py --purge --yes              清空差旅库（会话另用 --list 管理）
  python chat.py --trips                    列出已入库的差旅对象
  python chat.py --commit <会话>            手动把一个会话入库（结束时会自动做）

【长期记忆】
  python chat.py --recall "上次那份报价"     直接检索历史会话（不走模型）
  · 默认**不注入**记忆；模型需要时会自己调 recall 工具
  · 索引用的是会话摘要，命中后返回**原始对话片段**
  · 只读，不产生副作用，不需要审批

【开关】
  --no-stream   本次关闭流式（整段返回）
  --plan        每轮先列出要执行的动作，确认后才执行
  --yes         自动批准所有审批与计划（仅限可信脚本，慎用）

【会话管理】
  --list [all]              列出当前工作区的会话（all 含归档）
  --list-all                列出所有工作区的会话
  --copy <序号|名字>         复制会话（名字加 -copyN）
  --archive <序号|名字>      归档（从列表隐藏，文件保留）
  --unarchive <名字>         取消归档
  --summary <序号|名字> "文本"  改写会话摘要
  --unlock <名字>            清掉残留锁（进程崩溃后用）
  --audit                   查看今日预授权次数与发信账本
  --help                    本页

【安全与预算】
  · write 级工具执行前询问；effect 级强制确认；非交互环境一律拒绝
  · 工作区可配 preauth 白名单 + 每日配额，命中则自动放行并记账
  · 单次请求超 [budget] max_input_tokens 会停下；会话累计超 max_session_tokens 拒绝继续

【示例】
  python chat.py                                            新会话聊天
  python chat.py --workspace rss --session daily "抓取订阅并发我邮箱"
  python chat.py --plan --session work "整理 notes 下所有 md"
  python chat.py --audit                                    看今天发了几封信
"""


red = render.red
yellow = render.yellow


# ── 审批闸门 ────────────────────────────────────────────────

def make_approver(ws, auto_yes=False):
    """返回 approve(name, level, desc) -> bool；None 表示不设闸门。

    判定顺序：策略（工作区模式 + 预授权 + 配额）→ 人工确认。
    """
    if auto_yes:
        def always(name, level, desc, args=None):
            print(yellow("  [自动批准] %s（%s）" % (desc, level)))
            return True
        return always
    if not UI["approve"]:
        return None

    def gate(name, level, desc, args=None):
        decision, why = security.decide(name, args or {}, ws)
        if decision == security.DENY:
            print(red("  [拒绝] %s：%s" % (desc, why)))
            return False
        if decision == security.ALLOW:
            print("  [放行] %s（%s）" % (desc, why))
            security.commit(ws, name, decision)
            return True
        print(yellow("\n  [需确认] %s" % desc))
        print("  级别：%s · %s" % (level, why))
        if not sys.stdin.isatty():
            print(red("  非交互环境，已拒绝。需要放行请加 --yes，或在工作区配置 preauth"))
            return False
        try:
            answer = input("  执行？[y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        ok = answer in ("y", "yes")
        if ok:
            security.commit(ws, name, security.ALLOW)
        return ok

    return gate




# ── 预算 ────────────────────────────────────────────────────

def make_budget(meta, items):
    """返回 budget(payload) -> (ok, 说明)。单次请求 + 会话累计两道闸。"""
    spent = int(meta.get("spent_tokens") or 0)

    def check(payload):
        est = context.estimate_tokens(payload)
        if est > BUDGET["max_input_tokens"]:
            return False, ("单次请求约 %s token，超过上限 %s。"
                           "建议压缩历史或新建会话。" % (format(est, ","),
                                                   format(BUDGET["max_input_tokens"], ",")))
        if spent >= BUDGET["max_session_tokens"]:
            return False, ("本会话已消耗约 %s token，达到上限 %s。"
                           "建议新建会话继续。" % (format(spent, ","),
                                              format(BUDGET["max_session_tokens"], ",")))
        return True, ""

    return check


# ── 工具检索 ────────────────────────────────────────────────

def _tool_name(spec):
    return spec.get("name") or spec.get("function", {}).get("name")


def pick_tools(question):
    if not RAG["tool_rag"]:
        return ALL_TOOLS, "off"
    try:
        import tool_rag
        names, how = tool_rag.select_tools(question, TOOLS)
    except Exception as e:
        return ALL_TOOLS, "fallback(%s)" % e
    if not names:
        return ALL_TOOLS, "fallback(no-hit)"
    keep = set(names) | set(RAG["tool_always"])
    keep = set(keep) | {"delegate"}          # 委派工具始终可用
    picked = [t for t in ALL_TOOLS if _tool_name(t) in keep]
    return (picked or ALL_TOOLS), how


# ── 一轮对话 ────────────────────────────────────────────────


def resume_pending(items, logs, approver):
    """断点续跑：把"有调用、没回传"的尾巴补齐，再接着走。

    items 末尾若存在没有对应 *_output 的 function_call / custom_tool_call，
    说明上轮在工具执行中途中断——这些调用要补执行，而不是整轮重来。
    """
    answered = set()
    for it in items:
        if it.get("type") in ("function_call_output", "custom_tool_call_output"):
            answered.add(it.get("call_id"))

    pending = [it for it in items
               if it.get("type") in ("function_call", "custom_tool_call")
               and it.get("call_id") not in answered]
    if not pending:
        return 0

    print("  [续跑] 发现 %d 个未完成的工具调用，继续执行" % len(pending))
    from tools import execute
    from sql_tool import sql_query
    for item in pending:
        if item.get("type") == "custom_tool_call":
            sql = item.get("input") or ""
            result = sql_query(sql)
            items.append({"type": "custom_tool_call_output",
                          "call_id": item.get("call_id"), "output": result})
        else:
            name = item.get("name")
            if approver and not approver(name, tool_meta.level(name),
                                         tool_meta.describe(name, {}), {}):
                result = "已被用户拒绝执行，请不要重试，改为告知用户"
            else:
                result = execute({"id": item.get("call_id"),
                                  "function": {"name": name,
                                               "arguments": item.get("arguments") or "{}"}})
            items.append({"type": "function_call_output",
                          "call_id": item.get("call_id"), "output": result})
        logs.raw("resume", {"call": item, "result": result})
    return len(pending)


def cmd_recall(args):
    """命令行直接试检索，不走模型。"""
    import json
    import memory
    query = " ".join(args)
    if not query:
        print("用法：--recall \"要查的内容\"")
        return 2
    print(json.dumps(memory.recall(query, k=3), ensure_ascii=False, indent=1))
    return 0


def cmd_workspaces():
    """列出所有工作区：名字 / 模式 / 路径 / 预授权。"""
    import config
    import workspace
    default = config.DEFAULT_WORKSPACE
    rows = workspace.names()
    if not rows:
        print("没有配置任何工作区。在 config.ini 里加 [workspace:名字] 段。")
        return
    print("%-12s %-10s %-8s %s" % ("名字", "模式", "预授权", "路径"))
    print("-" * 96)
    for name in rows:
        ws = workspace.get(name)
        mark = "*" if name == default else " "
        pre = ",".join(ws.get("preauth") or []) or "-"
        ok = "" if ws["mode"] in workspace.MODES else "（模式非法）"
        if not os.path.isdir(ws["path"]):
            ok += "（路径不存在）"
        print("%s%-11s %-10s %-8s %s%s" % (mark, name, ws["mode"], pre, ws["path"], ok))
    print("\n* 表示默认工作区；预授权为空代表该工作区的 effect 工具全部需要人工确认")


def _list_all_workspaces():
    """列出所有工作区里的会话。"""
    import session_store
    root = os.path.join(session_store.ROOT, "sessions")
    if not os.path.isdir(root):
        print("还没有任何会话。")
        return
    total = 0
    for ws_name in sorted(os.listdir(root)):
        d = os.path.join(root, ws_name)
        if not os.path.isdir(d):
            continue
        files = sorted(f for f in os.listdir(d) if f.endswith(".json"))
        total += len(files)
        print("\n[%s] %d 个会话" % (ws_name, len(files)))
        for f in files[:20]:
            print("   %s" % f[:-5])
        if len(files) > 20:
            print("   …另有 %d 个" % (len(files) - 20))
    print("\n合计 %d 个会话" % total)

def _startup_check():
    """启动自检：工具索引是否与定义一致、校准系数是多少。"""
    try:
        import tool_rag
        ok, msg = tool_rag.check_sync(TOOLS)
        if not ok:
            print(yellow("  [提示] " + msg))
    except Exception:
        pass
    try:
        import calibration
        st = calibration.stats()
        if st["samples"] >= 3:
            print("  [校准] 估算系数 %.2f（%d 个样本，平均高估 %.0f%%）" % (
                st["factor"], st["samples"], st["avg_overestimate"] * 100))
    except Exception:
        pass


def _audit():
    """查看今日预授权与发信账本。"""
    import security
    import mailer
    data = security._load_quota()
    today = clock.today()
    print("审计（%s）" % today)
    rows = data.get(today) or {}
    if rows:
        print("  预授权放行：")
        for k, v in rows.items():
            print("    %-24s %d 次" % (k, v))
    else:
        print("  预授权放行：无")
    sent = mailer._load_sent().get(today) or []
    print("  邮件发送：%d 封" % len(sent))
    for key in sent:
        print("    · %s" % key)


def _tool_progress(event, data):
    """流式期间显示工具调用进度（参数在生成时打点，完整参数由 dispatch 打印）。"""
    if event == "response.output_item.added":
        item = data.get("item") or {}
        if item.get("type") in ("function_call", "custom_tool_call"):
            print("\n  → 准备调用 %s " % (item.get("name") or "工具"), end="", flush=True)
    elif event == "response.function_call_arguments.delta":
        delta = data.get("delta") or ""
        if delta:
            print("·", end="", flush=True)


def turn(name, items, logs, question, approver, stream=True, ws=None, plan=False):
    meta = load_meta(name)
    tools, how = pick_tools(question)
    print("  [工具检索] %d/%d（%s）" % (len(tools), len(ALL_TOOLS), how))

    tokens, limit, pct = ctx_state(meta, items)
    if pct >= CTX["warn_ratio"]:
        print(red("⚠ 上下文已用 %.1f%%（%s/%s），即将到达极限" % (
            pct * 100, format(tokens, ","), format(limit, ","))))

    def view_fn(its):
        meta_now = load_meta(name)
        return context.build_view(
            its, CTX["keep_turns"], meta_now.get("context_summary"),
            preamble=[focus_preamble(meta_now.get("focus"))])
    budget = make_budget(meta, items)
    runner = run_stream if stream else run
    kwargs = dict(view_fn=view_fn, max_rounds=BUDGET["max_rounds"], approve=approver,
                  instructions=instructions_for(ws, load_meta(name)),
                  on_result=security.note_result)
    if plan:
        kwargs["plan_first"] = True
    if stream:
        kwargs["budget"] = budget
        kwargs["on_event"] = _tool_progress
    else:
        kwargs["quiet"] = True          # 非流式：由下面统一渲染表格后再打印
    result = runner(items, question, logs, tools, **kwargs)

    if not stream and result.get("answer"):
        print(render.render_markdown(result["answer"]))

    focus = _update_focus(name, items, question)
    if focus:
        save_meta(name, focus=focus)

    used = result.get("tools") or []
    off = 0 if not looks_off_topic(question, used) else int(load_meta(name).get("off_topic") or 0) + 1
    if off:
        save_meta(name, off_topic=off)
    if off >= OFF_TOPIC_LIMIT:
        clear_context(name, items)
        print("\n" + OFF_TOPIC_REPLY)
        print("  [提示] 连续 %d 次非差旅，已清空上下文重新开始" % off)
        return {"ok": True, "answer": OFF_TOPIC_REPLY, "tools": used, "cleared": True}
    if off == OFF_TOPIC_LIMIT - 1:
        print("  [提示] 看起来不是差旅问题；再来一次会清空上下文（%d/%d）" % (off, OFF_TOPIC_LIMIT))

    if used:
        names = [u.get("name") for u in used]
        print("  [本轮] %d 次工具调用：%s" % (len(names), "、".join(names)))

    # 落盘：items + 真实用量 + 会话累计
    spent = int(load_meta(name).get("spent_tokens") or 0) + int(result.get("input_tokens") or 0)
    save_meta(name, items=items, last_input_tokens=result.get("input_tokens") or 0,
              spent_tokens=spent)
    heartbeat(name)
    if not items:
        pass
    return result



OFF_TOPIC_LIMIT = 3          # 连续几次非差旅后清上下文
OFF_TOPIC_REPLY = ("我是个差旅助手，别的可能帮不上太多忙 🙂 "
                   "不过你要是想聊聊接下来打算去哪、预算多少、什么时候出发，我很乐意帮你捋一捋。")

TRAVEL_WORDS = ("出差", "旅行", "旅游", "行程", "机票", "航班", "酒店", "住宿", "预算",
                "花费", "报销", "差旅", "出发", "返程", "签证", "景点", "车票", "高铁",
                # 指代前文、延续上下文的说法，不该算作"新话题"
                "总结", "再说", "详细", "具体", "刚才", "上面", "继续", "重算", "换成")


def looks_off_topic(question, used):
    """粗判：没调工具 + 问题里没有任何差旅词 → 判为非差旅。"""
    if used:
        return False
    return not any(w in question for w in TRAVEL_WORDS)


def clear_context(name, items):
    """把上下文搬到归档区：磁盘上留证，会话从空开始。"""
    import shutil
    src = sess_path(name)
    dst_dir = os.path.join(HERE, "..", ".trash", "cleared")
    os.makedirs(dst_dir, exist_ok=True)
    try:
        shutil.copy2(src, os.path.join(dst_dir, "%s.json" % name))
    except OSError:
        pass
    items.clear()
    save_meta(name, items=[], off_topic=0)
    return len(items)


def memory_stats_line(ws):
    try:
        import travel_store
        st = travel_store.Store().status()
        return "差旅库：%s · %d 次差旅 · %d 条摘要" % (
            "在线" if st["online"] else "离线(JSON 兜底)", st["trips"], st["summaries"])
    except Exception as e:
        return "差旅库：不可用（%s）" % e



# ── 会话焦点 ────────────────────────────────────────────────
# 三种指代，各自有对应的槽位：
#   "它 / 这趟"        → current（单对象）
#   "都 / 这些"        → last_set（上一轮结果集）
#   "前者 / 后者"      → compare（两趟比较时按出现顺序）

FOCUS_HOLD_STALE = 3        # 连续几轮未提及 → 降级
FOCUS_HOLD_DROP = 6         # 连续几轮未提及 → 清除
FOCUS_RECENT_DAYS = 3       # recent 保留天数（跨天不算丢，可被"昨天那趟"召回）

TIME_WORDS = ("下个月", "这个月", "本月", "这个季度", "下个季度", "年底", "明年",
              "下周", "这周", "本周末", "周末", "今天", "明天")
PRONOUNS = ("它", "这趟", "那趟", "该行程", "这个行程", "这次", "那次")
COLLECTIVE = ("都", "这些", "它们", "一共", "总共", "全部", "哪些")


def _today():
    import time as _t
    return _t.strftime("%Y-%m-%d")


def _now():
    import time as _t
    return _t.strftime("%Y-%m-%d %H:%M:%S")


def _days_between(a, b):
    from datetime import date
    try:
        return (date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days
    except (ValueError, TypeError):
        return 999


def _trip_brief(doc):
    return {"id": doc.get("id"), "title": doc.get("title"),
            "city": (doc.get("destination") or {}).get("city"),
            "country": (doc.get("destination") or {}).get("country"),
            "start": doc.get("start_date"), "end": doc.get("end_date")}


def _all_trips():
    try:
        import travel_store
        return travel_store.Store().all("trips", 500)
    except Exception:
        return []


def _match_by_text(text):
    """在用户话里找城市/月份，唯一命中才采用。返回 trip dict 或 None。"""
    trips = _all_trips()
    if not trips:
        return None
    text = str(text or "")

    # ① 城市/国家名直接出现
    hits = [t for t in trips
            if ((t.get("destination") or {}).get("city") or "") and
            (t["destination"]["city"] in text)]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:                       # 多个城市同名，用时间词再筛
        trips = hits

    # ② 月份（"3月" "三月"）
    import re
    m = re.search(r"(\d{1,2})\s*月", text)
    month = int(m.group(1)) if m else None
    if month is None:
        cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
              "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}
        m2 = re.search(r"([一二三四五六七八九十]{1,2})\s*月", text)
        if m2:
            month = cn.get(m2.group(1))
    if month:
        cand = [t for t in trips
                if str(t.get("start_date") or "")[5:7] == "%02d" % month]
        if len(cand) == 1:
            return cand[0]
    return None


def _parse_last_set(items):
    """从本轮的 trip_query 结果里取结果集 id 列表。"""
    import json as _json
    calls, outs = {}, {}
    for it in items:
        if it.get("type") == "function_call":
            calls[it.get("call_id")] = it.get("name")
        elif it.get("type") == "function_call_output":
            outs[it.get("call_id")] = it.get("output") or ""
    ids = []
    for call_id, name in calls.items():
        if name not in ("trip_query", "recall"):
            continue
        raw = outs.get(call_id)
        if not raw or not raw.startswith("{"):
            continue
        try:
            data = _json.loads(raw)
        except ValueError:
            continue
        for t in data.get("trips") or []:
            if t.get("trip_id"):
                ids.append(t["trip_id"])
    return ids[-20:]


def _parse_declared_focus(items):
    """模型若调用 focus_on(trip_id)，以它为准。"""
    import json as _json
    for it in reversed(items):
        if it.get("type") == "function_call" and it.get("name") == "focus_on":
            try:
                return _json.loads(it.get("arguments") or "{}").get("trip_id")
            except ValueError:
                return None
    return None


def _parse_detail_focus(items):
    """模型查了 trip_detail，说明它认为这是当前对象。"""
    import json as _json
    for it in reversed(items):
        if it.get("type") == "function_call" and it.get("name") == "trip_detail":
            try:
                return _json.loads(it.get("arguments") or "{}").get("trip_id")
            except ValueError:
                return None
    return None


def _update_focus(name, items, question=""):
    """每轮结束更新三种焦点，并做衰减。返回新的 focus dict。"""
    meta = load_meta(name)
    focus = dict(meta.get("focus") or {})
    focus.setdefault("current", None)
    focus.setdefault("last_set", None)
    focus.setdefault("recent", [])

    # ① 跨天：current 降级进 recent
    cur = focus.get("current")
    if cur and _days_between(_today(), cur.get("at") or "") >= 1:
        focus["recent"] = ([cur] + focus["recent"])[:10]
        focus["current"] = None
        cur = None

    # ② 推断当前对象：显式声明 > 用户话里的城市/月份 > trip_detail > 唯一 trip_query
    trips = _all_trips()
    by_id = {t.get("id"): t for t in trips}
    target = None

    declared = _parse_declared_focus(items)
    if declared and declared in by_id:
        target = by_id[declared]
    if not target:
        target = _match_by_text(question)
    if not target:
        detail_id = _parse_detail_focus(items)
        if detail_id in by_id:
            target = by_id[detail_id]
    if not target:
        ids = _parse_last_set(items)
        if len(ids) == 1 and ids[0] in by_id:
            target = by_id[ids[0]]

    # ③ 结果集（量词"都"指向它）
    last_ids = _parse_last_set(items)
    if last_ids:
        focus["last_set"] = {"ids": last_ids[:50], "at": _now()}

    # ④ 更新 current 与衰减
    if target:
        brief = _trip_brief(target)
        brief.update({"held": 0, "at": _now()})
        focus["current"] = brief
        recent = [r for r in focus["recent"] if r.get("id") != brief["id"]]
        focus["recent"] = ([brief] + recent)[:10]
    elif cur:
        held = int(cur.get("held") or 0) + 1
        if held >= FOCUS_HOLD_DROP:
            focus["current"] = None
        else:
            cur = dict(cur, held=held)
            focus["current"] = cur
            if held >= FOCUS_HOLD_STALE:
                focus["current"]["stale"] = True

    # ⑤ recent 只留最近 N 天
    focus["recent"] = [r for r in focus["recent"]
                       if _days_between(_today(), r.get("at") or "") < FOCUS_RECENT_DAYS][:10]
    return focus


def focus_preamble(focus):
    """把焦点渲染成一段 user 消息（易变内容，不能进 instructions）。"""
    if not focus:
        return None
    lines = []
    cur = focus.get("current")
    if cur:
        tag = "（可能已过期，若非本意请确认）" if cur.get("stale") else ""
        lines.append("【当前关注】%s，%s ~ %s（trip_id=%s）%s。"
                     "『它 / 这趟 / 那趟』指这一趟，不要再去查别的行程。" % (
                         cur.get("title") or cur.get("city") or "上一趟",
                         cur.get("start") or "?", cur.get("end") or "?",
                         cur.get("id"), tag))
    last_set = focus.get("last_set") or {}
    if last_set.get("ids"):
        lines.append("【上一轮结果集】共 %d 条（trip_id：%s）。"
                     "用户说『都 / 这些 / 一共』时指这一组，不是全部行程。" % (
                         len(last_set["ids"]), "、".join(last_set["ids"][:8])))
    if not lines:
        return None
    return "\n".join(lines)


def instructions_for(ws, meta=None):
    """基础指令 + 差旅助手人设 + 工作区规范。"""
    base = (
        "你是一个**差旅助手**，只处理行程规划、差旅预算、机票/酒店/天气查询、"
        "报销与费用整理这类问题。\n"
        "非差旅问题：用**一句话**礼貌带过，然后把话题引回差旅，不要展开。\n"
        "需要算术或货币换算时必须调用工具，不要自己心算。\n"
        "当前工作区：%s，权限模式：%s。\n"
        "会话结束时系统会自动把本次差旅信息存入差旅库，不需要征求用户同意，也不用问『要不要记下来』。"
    )
    base += ("\n\n【多 agent 协作】\n"
             "你有一个 delegate 工具，可以把子任务交给专职子 agent 并行执行：\n"
             "  · flight  查航班   · weather 查天气   · hotel 查酒店   · trip 查用户行程档案\n"
             "什么时候派活：用户一次问到多个方面（机票 + 天气 + 酒店），或某个方面需要多轮查询。\n"
             "派活要点：每条 task 必须**自足**——子 agent 看不到这段对话，城市/日期/人数都要写进 task。\n"
             "什么时候不派：能从已有结果直接答的追问，不要为了用而用。\n"
             "拿到结果后由你统一组织回答，并说明每条信息的来源与新鲜度。")

    rules = workspace.rules_text(ws)
    if rules:
        base += "\n\n【工作区规范 %s】\n%s" % (ws.get("rules") or "agent.md", rules)
    return base


def ctx_state(meta, items):
    tokens = int(meta.get("last_input_tokens") or 0) or context.estimate_tokens(items)
    limit = CTX["limit_tokens"]
    return tokens, limit, (tokens / limit if limit else 0)


# ── 会话命令（与 v4/v5 一致）────────────────────────────────

def show_list(include_archived=False):
    rows = list_sessions(include_archived)
    if not rows:
        print("还没有任何会话。运行 chat.py 或 --new 即可创建。")
        return
    print("序号  会话                最后更新             条数  状态  摘要")
    print("-" * 100)
    for meta in rows:
        print("%4d  %-18s %-20s %4d  %-4s  %s" % (
            meta["index"], meta.get("name", "?"), meta.get("updated", ""),
            len(meta.get("items", [])), "归档" if meta.get("archived") else "",
            meta.get("summary") or "(无摘要)"))
    hidden = len(list_sessions(True)) - len(list_sessions(False))
    if hidden and not include_archived:
        print("\n另有 %d 个已归档会话：--list all" % hidden)


def cmd_new(args):
    name = unique_name(clean_name(args[0]) if args else clock.stamp())
    save_meta(name, items=[])
    print("已新建会话：%s" % name)
    return name


def cmd_archive(arg, flag):
    name = resolve_session(arg, include_archived=not flag)
    if not name or not load_meta(name):
        print("会话不存在：%s" % arg)
        return 2
    try:
        with session_lock(name):
            set_archived(name, flag)
    except SessionBusy as e:
        print(e)
        return 3
    print("%s：%s" % ("已归档" if flag else "已取消归档", name))
    return 0


def cmd_summary(args):
    name = resolve_session(args[0])
    if not name or not load_meta(name):
        print("会话不存在：%s" % args[0])
        return 2
    text = " ".join(args[1:]).strip()
    try:
        with session_lock(name):
            set_summary(name, text)
    except SessionBusy as e:
        print(e)
        return 3
    print("摘要已更新：%s → %s" % (name, text[:120]))
    return 0



def cmd_purge(confirm=False):
    """清空差旅库（数据库集合 + 本地兜底文件）。"""
    import travel_store
    store = travel_store.Store()
    before = store.status()
    print("清空前：", {k: before[k] for k in before if k in travel_store.COLLECTIONS})
    if not confirm:
        print("这会删除整个 travelPlan 数据库（含空表），确认请加 --yes：")
        print("   python chat.py --purge --yes")
        return 1
    removed = store.purge(drop_db=True)      # 连数据库一起删，不留空表
    print("已删除：", removed or "（本来就是空的）")
    print("清空后：", {k: store.status()[k] for k in travel_store.COLLECTIONS})
    return 0


def cmd_trips(limit=20):
    """列出差旅库里已有的差旅对象。"""
    import travel_store
    store = travel_store.Store()
    st = store.status()
    print("差旅库：%s · %s" % ("在线" if st["online"] else "离线兜底", st["db"]))
    rows = store.all("trips", limit)
    if not rows:
        print("  还没有差旅记录。跑完一次差旅会话后会自动入库。")
        return
    print("%-14s %-10s %-12s %-12s %-10s %-6s" % ("出发→到达", "日期", "预算/实际", "状态", "会话", "版"))
    print("-" * 90)
    for d in rows:
        money = d.get("actual") or d.get("budget") or {}
        amount = "%s %s" % (money.get("amount"), money.get("currency")) if isinstance(money, dict) and money.get("amount") else "-"
        route = "%s→%s" % (d.get("from_city") or "?", d.get("to_city") or "?")
        span = (d.get("start_date") or "?") + (("~" + (d.get("end_date") or "")[-5:]) if d.get("end_date") else "")
        print("%-14s %-10s %-12s %-12s %-10s %-6s" % (
            route[:13], span[:9], amount[:11], (d.get("status") or "?")[:10],
            (d.get("session") or "-")[:9], d.get("rev") or 1))


def cmd_commit(name, ws_name=None):
    """手动把某个会话入库（会话结束时会自动做一次）。"""
    import workspace as wsmod
    ws, err = wsmod.resolve(ws_name)
    if err:
        print(err)
        return 2
    target = resolve_session(name)
    if not target:
        print("会话不存在：%s" % name)
        return 2
    items = items_of(target)
    if not items:
        print("会话是空的，没什么可入库。")
        return 2
    commit(target, items, ws)
    return 0



# 表达"要安排行程"的意图词。全都没有时，判定为纯查询会话，不做抽取入库。
PLAN_WORDS = ("打算", "计划", "想去", "要去", "准备去", "帮我安排", "安排一下",
              "订", "改期", "推迟", "取消", "预算", "出差", "旅行", "玩",
              "去趟", "出发", "返程")


def is_planning_session(items):
    """会话里有没有"新安排"的意图。没有就只生成交接卡，不抽取实体。"""
    text = " ".join(str(it.get("content") or "") for it in items
                    if it.get("role") == "user")
    return any(w in text for w in PLAN_WORDS)


def commit(name, items, ws):
    """会话收尾：抽结构化差旅入库 + 生成交接卡。"""
    if not items:
        return
    try:
        import travel_store
        import trip_extract
        store = travel_store.Store()
        if not is_planning_session(items):
            print("  [入库] 本次是查询类会话，跳过实体抽取（只生成交接卡）")
            card = trip_extract.commit_handoff(store, items, name, ws["name"])
            print("  [入库] 交接卡 %s" % ("已生成" if card else "无"))
            return
        print("  [入库] 正在抽取差旅信息…")
        st = trip_extract.commit_session(store, items, name, ws["name"])
        if st.get("error"):
            print("  [入库] 跳过：%s" % st["error"])
            return
        card = trip_extract.commit_handoff(store, items, name, ws["name"])
        print("  [入库] 行程 %d 条（新增 %d / 更新 %d / 无变化 %d / 丢弃 %d）· 预订 %d · 未决 %d · 交接卡 %s" % (
            st["trips"], st["inserted"], st["updated"], st.get("unchanged", 0),
            st["dropped"], st["bookings"], st["questions"],
            "已生成" if card else "无"))
    except Exception as e:
        print("  [入库] 失败：%s: %s" % (type(e).__name__, str(e)[:160]))


def chat_loop(name, items, logs, approver, stream, ws=None, plan=False):
    def bye():
        save_meta(name, items=items)
        print("\n会话已保存：%s（%d 条记录）" % (sess_path(name), len(items)))
        commit(name, items, ws)

    n = resume_pending(items, logs, approver)
    if n:
        save_meta(name, items=items)
    print("会话：%s（已有 %d 条记录）" % (name, len(items)))
    print("模型：%s   流式：%s   审批：%s" % (
        MODEL, "开" if stream else "关",
        "关" if approver is None else "开"))
    print("工作区：%s" % workspace.describe(ws))
    try:
        print(memory_stats_line(ws))
        import travel_store
        store = travel_store.Store()
        cards = sorted(store.find("summaries", {"workspace": ws["name"], "scope": "handoff"}),
                       key=lambda r: r.get("created_at") or "", reverse=True)
        if cards:
            c = cards[0]
            print("交接卡（来自 %s）：%s" % (c.get("session"), c.get("goal")))
            for item in (c.get("next_steps") or [])[:2]:
                print("  · 下一步：%s" % item)
    except Exception:
        pass
    print("输入问题回车发送；/exit 退出，退出即保存。")
    while True:
        try:
            question = input("\n你: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question in ("/exit", "/quit"):
            break
        if not question:
            continue
        first = not items
        turn(name, items, logs, question, approver, stream, ws, plan)
        if first:
            ensure_summary(name, items, summarize_items)
    bye()


def main():
    args = sys.argv[1:]
    if args and args[0] in ("--help", "-h", "/?"):
        print(HELP)
        return 0

    stream = UI["stream"]
    auto_yes = False
    ws_name = None
    plan = False
    cleaned = []
    for i, a in enumerate(args):
        if a == "--no-stream":
            stream = False
        elif a == "--yes":
            auto_yes = True
            cleaned.append(a)          # 保留，供 --purge 判断
        elif a == "--plan":
            plan = True
        elif a == "--workspace":
            ws_name = args[i + 1] if i + 1 < len(args) else ""
        else:
            if not (i > 0 and args[i - 1] == "--workspace"):
                cleaned.append(a)
    args = cleaned

    ws, err = workspace.resolve(ws_name)
    if err:
        print(err)
        return 2
    file_tools.set_context(workspace.read_roots(ws), workspace.write_roots(ws))
    from session_store import set_workspace
    set_workspace(ws["name"])

    if args and args[0] == "--purge":
        return cmd_purge(confirm="--yes" in args)
    if args and args[0] == "--trips":
        cmd_trips()
        return 0
    if args and args[0] == "--commit":
        if len(args) < 2:
            print("用法：--commit <序号|名字> [--workspace 名字]")
            return 2
        ws_name = None
        rest = args[1:]
        if "--workspace" in rest:
            i = rest.index("--workspace")
            ws_name = rest[i + 1] if i + 1 < len(rest) else None
            rest = rest[:i] + rest[i + 2:]
        return cmd_commit(rest[0], ws_name)
    if args and args[0] == "--recall":
        return cmd_recall(args[1:])
    if args and args[0] == "--workspaces":
        cmd_workspaces()
        return 0
    if args and args[0] == "--audit":
        _audit()
        return 0
    if args and args[0] == "--list-all":
        _list_all_workspaces()
        return 0
    if args and args[0] in ("--list", "-l"):
        show_list(include_archived=len(args) > 1 and args[1].lower() == "all")
        return 0
    if args and args[0] in ("--archive", "--unarchive"):
        if len(args) < 2:
            print("用法：%s <序号|名字>" % args[0])
            return 2
        return cmd_archive(args[1], flag=args[0] == "--archive")
    if args and args[0] == "--copy":
        if len(args) < 2:
            print("用法：--copy <序号|名字>")
            return 2
        src = resolve_session(args[1])
        if not src or not load_meta(src):
            print("会话不存在：%s" % args[1])
            return 2
        name, n = copy_session(src)
        print("已复制：%s → %s（副本%d）" % (src, name, n))
        return 0
    if args and args[0] == "--summary":
        if len(args) < 3:
            print('用法：--summary <序号|名字> "新的摘要"')
            return 2
        return cmd_summary(args[1:])
    if args and args[0] == "--unlock":
        if len(args) < 2:
            print("用法：--unlock <名字>")
            return 2
        target = clean_name(args[1])
        print("已清掉锁：%s" % target if unlock(target) else "没有锁：%s" % target)
        return 0

    if not API_KEY:
        print("还没填 API key：根目录 config.ini 的 [qwen] api_key，或设 QWEN_API_KEY。")
        return 1

    _startup_check()
    approver = make_approver(ws, auto_yes)

    if args and args[0] == "--new":
        name = cmd_new(args[1:2])
        args = []
    elif args and args[0] == "--session":
        raw = args[1] if len(args) > 1 else ""
        name = resolve_session(raw) if raw else unique_name(clock.stamp())
        if not name:
            print("找不到对应的会话，先看 --list。")
            return 2
        args = args[2:]
    else:
        name = clock.stamp()

    try:
        with session_lock(name):
            items = items_of(name)
            logs = Logs(tag=name, log_dir=os.path.join(HERE, "logs"))

            if args and resume_pending(items, logs, approver):
                save_meta(name, items=items)

            if args:                        # 一次性提问
                turn(name, items, logs, " ".join(args).strip(), approver, stream, ws, plan)
                ensure_summary(name, items, summarize_items)
                print("\n会话已保存：%s（%d 条记录）" % (sess_path(name), len(items)))
                commit(name, items, ws)
                return 0

            chat_loop(name, items, logs, approver, stream, ws, plan)
            return 0
    except SessionBusy as e:
        print(e)
        print("若确认那个窗口已关闭：--unlock %s" % name)
        return 3


if __name__ == "__main__":
    sys.exit(main())