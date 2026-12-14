"""v4：会话持久化对话入口。

分工：
    chat.py           本文件：Responses 往返、摘要生成、CLI、输出
    session_store.py  会话存储与管理（不联网）
    ../common/        工具、日志、配置（v2/v3/v4 共用）

用法见 --help。
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))          # 共用模块

import context                                                 # noqa: E402
from config import API_KEY, BASE_URL, MODEL, CTX, RAG, TIMEOUT  # noqa: E402
from responses_loop import output_text, post, run, summarize_items
from logs import Logs                                          # noqa: E402
from sql_tool import SQL_TOOL, sql_query                       # noqa: E402
from tools import TOOLS, execute                               # noqa: E402

from session_store import (SessionBusy, clean_name, copy_session, ensure_summary,   # noqa: E402
                           heartbeat, items_of, list_sessions, load_meta,
                           local_summary, resolve_session, save_meta, sess_path,
                           session_lock, set_archived, set_summary, unique_name, unlock)

MAX_ROUNDS = 5
INSTRUCTIONS = "需要算术或货币换算时必须调用工具，不要自己心算。回答里给出最终数值。"

ALL_TOOLS = [dict(type="function", **s["function"]) for s in TOOLS] + [SQL_TOOL]


def _tool_name(spec):
    return spec.get("name") or spec.get("function", {}).get("name")


def pick_tools(question):
    """工具 RAG：按当前意图挑工具声明。不可用时退回全量。"""
    if not RAG["tool_rag"]:
        return ALL_TOOLS, "off"
    try:
        import tool_rag
        names, how = tool_rag.select_tools(question, TOOLS)
    except Exception as e:                       # 索引缺失/服务未起，一律退回全量
        return ALL_TOOLS, "fallback(%s)" % e
    if not names:
        return ALL_TOOLS, "fallback(no-hit)"
    keep = set(names) | set(RAG["tool_always"])
    picked = [t for t in ALL_TOOLS if _tool_name(t) in keep]
    return (picked or ALL_TOOLS), how

# ── 上下文：状态、红字提醒、按需压缩 ─────────────────────────

def red(text):
    """终端红字；Windows 下需先开启 VT 处理，失败则退回纯文本。"""
    if os.name == "nt":
        try:
            os.system("")
        except Exception:
            pass
    return "\033[31m%s\033[0m" % text


def ctx_state(meta, items):
    """(已用 token, 预算, 百分比)。优先用上一次真实 usage，其次估算。"""
    tokens = int(meta.get("last_input_tokens") or 0) or context.estimate_tokens(items)
    limit = CTX["limit_tokens"]
    return tokens, limit, (tokens / limit if limit else 0)


def maybe_compress(name, items, meta, logs):
    """达到阈值且已跨天未活动时，把较早轮次并进滚动摘要（一次模型调用）。"""
    ok, tokens, why = context.should_compress(meta, CTX["limit_tokens"], CTX["compress_ratio"])
    if not ok:
        return None
    old, _recent, cut = context.split_old_recent(items, CTX["keep_turns"])
    if not old:
        return None
    text = summarize_items(old) or context.digest(old)
    view = context.build_view(items, CTX["keep_turns"], summary=text)
    est = context.estimate_tokens(view)
    save_meta(name, context_summary=text, context_cursor=cut, context_tokens=est,
              last_input_tokens=est,          # 压缩后立刻按新体积计，避免继续报高
              context_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    logs.raw("compress", {"cursor": cut, "tokens_before": tokens,
                          "tokens_after_est": est})
    print("  [压缩] %d 条历史已并入摘要（%s，原 %d token）" % (cut, why, tokens))
    return text


HELP = """会话持久化对话工具

对话：
  python chat.py                            新会话（时间戳命名）
  python chat.py --session <序号|名字>        接续已有会话，不存在则新建
  python chat.py --session <序号|名字> "问题"  一次性提问

会话管理：
  --new [名字]              新建空会话（重名自动加后缀）并进入对话
  --list [all]              列出会话；加 all 连归档一起列
  --copy <序号|名字>        复制为新会话（名字加 -copyN，摘要加（副本N））
  --archive <序号|名字>     归档：从列表隐藏，内容保留
  --unarchive <名字>        取消归档
  --summary <序号|名字> "文本"   改写摘要
  --unlock <名字>           强制清掉锁（进程崩溃后遗留时用）
  --help                    显示本页

说明：
  * 序号按「最后更新」倒序，仅对刚显示的那份列表有效；长期引用请用名字。
  * 摘要只在首次对话后生成一次，之后不再自动改动；要改请用 --summary。
  * 每轮对话结束自动存盘，退出再存一次。
  * 归档不删除：文件仍在 sessions/ 下，--list all 可见。
  * 同一会话同一时间只允许一个窗口使用；被占用时退出码为 3。
  * 锁是租约式的：15 分钟无活动可被接管，进程崩溃不会永久锁死。
"""


# ═══════════════════════════════════════════════════════════════
#  Responses 往返
# ═══════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════
#  命令行
# ═══════════════════════════════════════════════════════════════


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
    print("接续：--session <序号|名字>    管理：--copy / --archive / --summary")


def cmd_new(args):
    name = unique_name(clean_name(args[0]) if args else time.strftime("%Y%m%d-%H%M"))
    save_meta(name, items=[])
    print("已新建会话：%s" % name)
    return name


def cmd_copy(arg):
    src = resolve_session(arg)
    if not src or not load_meta(src):
        print("会话不存在：%s" % arg)
        return
    name, n = copy_session(src)
    print("已复制：%s → %s（%d 条记录，副本%d）" % (src, name, len(items_of(name)), n))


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
        print("若确认那个窗口已关闭：--unlock %s" % name)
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
        print("若确认那个窗口已关闭：--unlock %s" % name)
        return 3
    print("摘要已更新：%s → %s" % (name, text[:120]))
    return 0


def chat_loop(name, items, logs):
    def bye():
        save_meta(name, items=items)
        print("\n会话已保存：%s（%d 条记录）" % (sess_path(name), len(items)))
        print("接续：--session %s" % name)

    print("会话：%s（已有 %d 条记录）" % (name, len(items)))
    print("模型：%s" % MODEL)

    # 上下文：先按需压缩（阈值 + 跨天），再报用量、必要时红字提醒
    meta = load_meta(name)
    maybe_compress(name, items, meta, logs)
    meta = load_meta(name)
    tokens, limit, pct = ctx_state(meta, items)
    print("上下文：%s / %s token（%.1f%%）%s" % (
        format(tokens, ","), format(limit, ","), pct * 100,
        "，含历史摘要" if meta.get("context_summary") else ""))
    if pct >= CTX["warn_ratio"]:
        print(red("⚠ 上下文长度即将到达极限（%.0f%%），建议新建会话或让我压缩历史。" % (pct * 100)))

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
        tools, how = pick_tools(question)
        print("  [工具检索] %d/%d（%s）" % (len(tools), len(ALL_TOOLS), how))
        summary = load_meta(name).get("context_summary")
        result = run(items, question, logs, tools,
                     view_fn=lambda its: context.build_view(its, CTX["keep_turns"], summary))
        if result["ok"]:
            save_meta(name, items=items, last_input_tokens=result["input_tokens"])
            heartbeat(name)                     # 顺手续租，长会话不被误接管
            if first:
                ensure_summary(name, items, summarize_items)   # 摘要只在首次后生成
            tokens, limit, pct = ctx_state(load_meta(name), items)
            if pct >= CTX["warn_ratio"]:
                print(red("⚠ 上下文已用 %.1f%%（%s/%s），即将到达极限" % (
                    pct * 100, format(tokens, ","), format(limit, ","))))
    bye()


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("--help", "-h", "/?"):
        print(HELP)
        return 0
    if args[0] in ("--list", "-l"):
        show_list(include_archived=len(args) > 1 and args[1].lower() == "all")
        return 0
    if args[0] in ("--archive", "--unarchive"):
        if len(args) < 2:
            print("用法：%s <序号|名字>" % args[0])
            return 2
        return cmd_archive(args[1], flag=args[0] == "--archive")
    if args[0] == "--copy":
        if len(args) < 2:
            print("用法：--copy <序号|名字>")
            return 2
        cmd_copy(args[1])
        return 0
    if args[0] == "--summary":
        if len(args) < 3:
            print('用法：--summary <序号|名字> "新的摘要"')
            return 2
        return cmd_summary(args[1:])

    if args[0] == "--unlock":
        if len(args) < 2:
            print("用法：--unlock <名字>")
            return 2
        target = clean_name(args[1])
        print("已清掉锁：%s" % target if unlock(target) else "没有锁：%s" % target)
        return 0

    if not API_KEY:
        print("还没填 API key：根目录 config.ini 的 [qwen] api_key，或设 QWEN_API_KEY。")
        return 1

    if args and args[0] == "--new":
        name = cmd_new(args[1:2])
        if len(args) > 2:
            print("提示：--new 只接一个名字。要一次性提问：--session %s \"问题\"" % name)
        args = []
    elif args and args[0] == "--session":
        raw = args[1] if len(args) > 1 else ""
        name = resolve_session(raw) if raw else time.strftime("%Y%m%d-%H%M")
        if not name:
            print("找不到对应的会话，先看 --list。")
            return 2
        args = args[2:]
    else:
        name = time.strftime("%Y%m%d-%H%M")

    try:
        with session_lock(name):                # 同一会话独占，防止两个窗口互相覆盖
            items = items_of(name)
            logs = Logs(tag=name, log_dir=os.path.join(HERE, "logs"))

            if args:                            # 一次性提问
                question = " ".join(args).strip()
                tools, how = pick_tools(question)
                print("  [工具检索] %d/%d（%s）" % (len(tools), len(ALL_TOOLS), how))
                meta = load_meta(name)
                maybe_compress(name, items, meta, logs)
                tokens, limit, pct = ctx_state(load_meta(name), items)
                print("上下文：%s / %s token（%.1f%%）%s" % (
                    format(tokens, ","), format(limit, ","), pct * 100,
                    "，含历史摘要" if load_meta(name).get("context_summary") else ""))
                if pct >= CTX["warn_ratio"]:
                    print(red("⚠ 上下文已用 %.1f%%（%s/%s），即将到达极限" % (
                        pct * 100, format(tokens, ","), format(limit, ","))))
                summary = load_meta(name).get("context_summary")
                result = run(items, question, logs, tools,
                     view_fn=lambda its: context.build_view(its, CTX["keep_turns"], summary))
                save_meta(name, items=items, last_input_tokens=result["input_tokens"])
                ensure_summary(name, items, summarize_items)
                print("\n会话已保存：%s（%d 条记录）" % (sess_path(name), len(items)))
                return 0 if result["ok"] else 1

            chat_loop(name, items, logs)
            return 0
    except SessionBusy as e:
        print(e)
        print("若确认那个窗口已关闭：--unlock %s" % name)
        return 3


if __name__ == "__main__":
    sys.exit(main())