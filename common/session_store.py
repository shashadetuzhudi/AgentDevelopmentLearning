"""会话存储与管理（不联网）。

职责：一个会话 = 一个 JSON 文件；提供读写、列举、解析、复制、归档、摘要写入。
本模块不 import 网络与模型代码：摘要生成由调用方以 callable 注入（依赖倒置），
因此存储层可以离线单测。

数据结构（sessions/<name>.json）：
    {
      "name": str,              # 会话名，唯一
      "updated": str,           # 最后更新时间，只在对话写入时变
      "archived": bool,         # 归档标记，不删除
      "summary": str,           # 摘要，首次对话后生成一次即冻结
      "summary_at": str,        # 摘要生成/改写时间
      "items": list             # Responses 的输入项，原样保存
    }
"""

import contextlib
import json
import os
import clock
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 项目根目录
WORKSPACE = "main"                                # 当前工作区（决定会话子目录）
# 命名空间：评测跑测试时会设 SESS_NS=eval，会话落 sessions/eval/<工作区>/，
# 不会污染用户自己的 sessions/main/。
SESS_NS = (os.environ.get("SESS_NS") or "").strip()


def _sess_dir(workspace=None):
    parts = [ROOT, "sessions"]
    if SESS_NS:
        parts.append(SESS_NS)
    parts.append(workspace or WORKSPACE)
    return os.path.join(*parts)


SESS_DIR = _sess_dir()
FMT = "%Y-%m-%d %H:%M:%S"
LEASE_SEC = 900          # 锁租约：无活动超过 15 分钟可被接管


class SessionBusy(Exception):
    """会话正被另一个进程占用。"""

    def __init__(self, name, lease=None, age=0):
        self.name = name
        self.lease = lease or {}
        self.age = age
        super().__init__("会话 %s 正被另一个窗口使用（pid=%s，最后活动 %s）"
                         % (name, self.lease.get("pid", "?"), self.lease.get("at", "?")))


# ── 路径与读写 ────────────────────────────────────────────────

def set_workspace(name):
    """切换工作区：会话落在 sessions/<工作区>/。老的根目录会话自动迁入 main。"""
    global WORKSPACE, SESS_DIR
    WORKSPACE = "".join(c for c in (name or "main") if c.isalnum() or c in "-_") or "main"
    SESS_DIR = _sess_dir(WORKSPACE)
    os.makedirs(SESS_DIR, exist_ok=True)
    _migrate_legacy()


def _migrate_legacy():
    """把历史上写在 sessions/*.json 的会话搬进默认工作区。"""
    root = os.path.join(ROOT, "sessions")
    if WORKSPACE != "main":
        return
    try:
        names = os.listdir(root)
    except OSError:
        return
    for fn in names:
        if not fn.endswith(".json"):
            continue
        src, dst = os.path.join(root, fn), os.path.join(SESS_DIR, fn)
        if not os.path.exists(dst):
            try:
                os.replace(src, dst)
            except OSError:
                pass


def current_workspace():
    return WORKSPACE


def sess_path(name):
    os.makedirs(SESS_DIR, exist_ok=True)
    return os.path.join(SESS_DIR, name + ".json")


def load_meta(name):
    """读一个会话；文件缺失、损坏或结构不对时返回 {}。"""
    path = sess_path(name)
    if not os.path.exists(path):
        return {}
    data = _read_json(path)
    return data if isinstance(data, dict) and data.get("name") else {}


def save_meta(name, items=None, **fields):
    """写一个会话。

    items 传了才算一次“对话动作”，才更新 updated；只改字段（摘要、归档）不动时间。
    写入走“临时文件 + os.replace”，保证任何时刻读到的都是完整文件。
    """
    meta = load_meta(name)
    meta["name"] = name
    meta.setdefault("archived", False)
    if items is not None:
        meta["items"] = items
        meta["updated"] = clock.now_str(FMT)
    else:
        meta.setdefault("updated", clock.now_str(FMT))
        meta.setdefault("items", [])
    meta.update(fields)

    path = sess_path(name)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)          # 同盘内原子替换
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return meta


# ── 通用小工具 ──────────────────────────────────────────────

def _read_json(path):
    try:
        # utf-8-sig：容忍记事本/PowerShell 写入的 BOM，否则 json 解析直接失败
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# ── 会话锁（租约式，防止两个窗口同时用同一会话）──────────────

def pid_alive(pid):
    """判断宿主进程是否还活着：死了的锁可以立刻接管，不必等租约。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def lock_path(name):
    os.makedirs(SESS_DIR, exist_ok=True)
    return os.path.join(SESS_DIR, name + ".lock")


def lock_info(name):
    """当前锁的持有信息；空 dict 表示没锁。"""
    return _read_json(lock_path(name))


@contextlib.contextmanager
def session_lock(name, takeover_after=LEASE_SEC):
    """独占一个会话。拿不到就抛 SessionBusy；租约过期的锁会被接管。"""
    path = lock_path(name)
    lease = _read_json(path)
    if lease:
        age = time.time() - float(lease.get("ts") or 0)
        if age < takeover_after and pid_alive(lease.get("pid")):
            raise SessionBusy(name, lease, age)
        os.replace(path, path + ".stale")      # 持有者已死或租约过期：接管并留证
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:                    # 抢锁失败
        raise SessionBusy(name, _read_json(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "ts": time.time(),
                       "at": clock.now_str(FMT)}, f)
        yield path
    finally:
        try:
            if _read_json(path).get("pid") == os.getpid():
                os.remove(path)
        except OSError:
            pass


def heartbeat(name):
    """刷新租约时间。长会话每轮调一次，避免被别的窗口当成过期锁接管。"""
    path = lock_path(name)
    lease = _read_json(path)
    if lease.get("pid") != os.getpid():
        return False
    lease["ts"] = time.time()
    lease["at"] = clock.now_str(FMT)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(lease, f)
        return True
    except OSError:
        return False


def unlock(name):
    """强制清掉锁（用于进程崩溃后遗留的锁）。返回是否真的删除了。"""
    path = lock_path(name)
    if not os.path.exists(path):
        return False
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def items_of(name):
    return load_meta(name).get("items", [])


# ── 名字 ────────────────────────────────────────────────────

def clean_name(raw):
    """只留字母数字与 -_，防止 ../ 之类的路径穿越；空则回落到时间戳。"""
    name = "".join(c for c in (raw or "") if c.isalnum() or c in "-_")
    return name or clock.stamp()


def unique_name(base):
    """重名就加 -2、-3……"""
    name, i = base, 1
    while os.path.exists(sess_path(name)):
        i += 1
        name = "%s-%d" % (base, i)
    return name


# ── 列举与解析 ──────────────────────────────────────────────

def list_sessions(include_archived=False):
    """按最后更新倒序返回元信息列表，每项带 index（从 1 起，供 CLI 显示）。"""
    if not os.path.isdir(SESS_DIR):
        return []
    rows = [m for m in (load_meta(fn[:-5]) for fn in os.listdir(SESS_DIR)
                        if fn.endswith(".json")) if m]
    if not include_archived:
        rows = [m for m in rows if not m.get("archived")]
    rows.sort(key=lambda m: m.get("updated", ""), reverse=True)
    for i, meta in enumerate(rows, 1):
        meta["index"] = i
    return rows


def resolve_session(arg, include_archived=False):
    """序号或名字 → 会话名。序号按当前可见列表解析，找不到返回 None。"""
    if arg.isdigit():
        rows = list_sessions(include_archived)
        idx = int(arg)
        if 1 <= idx <= len(rows):
            return rows[idx - 1]["name"]
        return None
    return clean_name(arg)


# ── 管理动作 ────────────────────────────────────────────────

def copy_session(src):
    """复制为新会话：名字 xxx-copyN，摘要追加（副本N）。返回 (新名, N)。"""
    old = load_meta(src)
    base = src + "-copy"
    name = unique_name(base)
    n = int(name[len(base):].lstrip("-") or 1)
    summary = old.get("summary") or local_summary(old.get("items", []))
    save_meta(name, items=list(old.get("items", [])),
              summary="%s（副本%d）" % (summary, n),
              summary_at=clock.now_str(FMT))
    return name, n


def set_archived(name, flag=True):
    return save_meta(name, archived=flag)


def set_summary(name, text):
    return save_meta(name, summary=text[:120], summary_at=clock.now_str(FMT))


# ── 摘要 ────────────────────────────────────────────────────

def user_lines(items):
    return [str(i.get("content") or "").replace("\n", " ")
            for i in items if i.get("role") == "user"]


def local_summary(items, n=24):
    """零成本兜底：首句 … 末句。"""
    qs = user_lines(items)
    if not qs:
        return "(空会话)"
    return qs[0][:n * 2] if len(qs) == 1 else "%s … %s" % (qs[0][:n], qs[-1][:n])


def ensure_summary(name, items, summarize=None):
    """摘要为空才生成——首次对话后一次，之后冻结。

    summarize(items) -> str 由调用方注入（通常是一次模型调用）；
    未注入或返回空时退到 local_summary，保证列表永远有内容。
    """
    if not items:
        return ""
    meta = load_meta(name)
    if meta.get("summary"):
        return meta["summary"]
    text = ""
    if summarize:
        try:
            text = (summarize(items) or "").strip()
        except Exception:
            text = ""
    text = text or local_summary(items)
    save_meta(name, summary=text, summary_at=clock.now_str(FMT))
    return text