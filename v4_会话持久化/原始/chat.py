"""v4：会话持久化对话入口（只做会话管理，不做工具检索与上下文压缩）。

分工：
    chat.py            本文件：对话往返、会话命令、摘要生成
    ../common/         工具、日志、配置、会话存储（session_store）
    sessions/          会话库在项目根目录，v4 与 v5 共用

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

from config import API_KEY, BASE_URL, MODEL, TIMEOUT            # noqa: E402
from logs import Logs                                          # noqa: E402
from sql_tool import SQL_TOOL, sql_query                       # noqa: E402
from tools import TOOLS, execute                               # noqa: E402

from session_store import (SessionBusy, clean_name, copy_session, ensure_summary,   # noqa: E402
                           heartbeat, items_of, list_sessions, load_meta,
                           local_summary, resolve_session, save_meta, sess_path,
                           session_lock, set_archived, set_summary, unique_name, unlock)

MAX_ROUNDS = 5
INSTRUCTIONS = "需要算术或货币换算时必须调用工具，不要自己心算。回答里给出最终数值。"

RESP_TOOLS = [dict(type="function", **s["function"]) for s in TOOLS] + [SQL_TOOL]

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
  * 锁是租约式的：持有进程已死或 15 分钟无活动即被接管。
"""


# ═══════════════════════════════════════════════════════════════
#  Responses 往返
# ═══════════════════════════════════════════════════════════════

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


def run(items, question, logs):
    """一问一答，最多 MAX_ROUNDS 轮工具调用。"""
    items.append({"role": "user", "content": question})
    logs.chat("你", question)

    for i in range(1, MAX_ROUNDS + 1):
        body = {"model": MODEL, "instructions": INSTRUCTIONS, "input": items,
                "tools": RESP_TOOLS, "store": False}
        logs.raw("request", {"round": i, "body": body})
        try:
            data = post(body)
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
        items.extend(output)

        calls = [o for o in output if o.get("type") == "function_call"]
        customs = [o for o in output if o.get("type") == "custom_tool_call"]
        if not calls and not customs:
            answer = output_text(data) or "(空)"
            print("\nQwen: %s" % answer)
            logs.chat("Qwen", answer)
            print("[tokens] %s" % logs.total_line())
            return True

        for item in customs:
            sql = item.get("input") or ""
            print("  [自由格式调用] %s" % sql)
            result = sql_query(sql)
            print("  [结果] %s" % result.replace("\n", " ⏎ "))
            logs.raw("tool", {"call": item, "result": result})
            logs.chat("工具", "```sql\n%s\n```\n→ `%s`" % (sql, result.replace("\n", " ⏎ ")))
            items.append({"type": "custom_tool_call_output",
                          "call_id": item.get("call_id"), "output": result})

        for item in calls:
            result = execute({"id": item.get("call_id"),
                              "function": {"name": item.get("name"),
                                           "arguments": item.get("arguments") or "{}"}})
            logs.raw("tool", {"call": item, "result": result})
            logs.chat("工具", "`%s(%s)` → `%s`" % (
                item.get("name"), item.get("arguments"), result))
            items.append({"type": "function_call_output",
                          "call_id": item.get("call_id"), "output": result})

    print("\n到达 %d 轮上限。" % MAX_ROUNDS)
    return False


# ═══════════════════════════════════════════════════════════════
#  摘要生成（唯一用到模型的管理动作）
# ═══════════════════════════════════════════════════════════════

def ai_summary(items):
    """只喂首末各两条 + 最后一句回复，输入 ≤1500 字符。"""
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
        if run(items, question, logs):
            save_meta(name, items=items)        # 每轮结束就存
            heartbeat(name)                     # 顺手续租
            if first:
                ensure_summary(name, items, ai_summary)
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
        with session_lock(name):                # 同一会话独占
            items = items_of(name)
            logs = Logs(tag=name, log_dir=os.path.join(HERE, "logs"))

            if args:                            # 一次性提问
                ok = run(items, " ".join(args).strip(), logs)
                save_meta(name, items=items)
                ensure_summary(name, items, ai_summary)
                print("\n会话已保存：%s（%d 条记录）" % (sess_path(name), len(items)))
                return 0 if ok else 1

            chat_loop(name, items, logs)
            return 0
    except SessionBusy as e:
        print(e)
        print("若确认那个窗口已关闭：--unlock %s" % name)
        return 3


if __name__ == "__main__":
    sys.exit(main())