"""后台刷新：让"过期数据"在用户无感知的情况下变新。

设计要点：

    1. **无感**：读到时先返回旧数据（标 stale），刷新在后台跑
    2. **不参与模型**：纯数据层行为，不写会话日志、不进审批
    3. **单飞（single-flight）**：同一个 key 同时只允许一个刷新
    4. **轻重分流**：
           汇率 / 天气（亚秒级）→ 线程
           航班 / 酒店（1~2 分钟）→ 子进程，脱离主进程也能活

失败一律静默：下次访问再试，不打扰用户。
"""

import os
import subprocess
import sys
import threading
import time

import clock
from config import ROOT

# 单飞表：key → 开始时间。超过 LOCK_TTL 秒视为僵死，允许重新触发。
_INFLIGHT = {}
_FAILS = {}                     # key → (时间戳, 原因)
_LOCK = threading.Lock()
LOCK_TTL = 180
FAIL_COOLDOWN = 600             # 失败后 10 分钟内不再重试同一个 key
LOG = os.path.join(ROOT, "state", "refresh.log")


def _log(message):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (clock.now_str(), message))
    except OSError:
        pass


def _acquire(key, respect_fail=True):
    now = time.time()
    with _LOCK:
        started = _INFLIGHT.get(key)
        if started and now - started < LOCK_TTL:
            return False
        if respect_fail:
            failed = _FAILS.get(key)
            if failed and now - failed[0] < FAIL_COOLDOWN:
                return False
        _INFLIGHT[key] = now
        return True


def _release(key, error=None):
    with _LOCK:
        _INFLIGHT.pop(key, None)
        if error:
            _FAILS[key] = (time.time(), str(error)[:200])
        else:
            _FAILS.pop(key, None)


def enabled():
    env = (os.environ.get("REFRESH_ENABLED") or "").strip().lower()
    if env in ("1", "true", "yes", "on"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    try:
        from config import DATA
        return bool(DATA.get("refresh_enabled", True))
    except Exception:
        return True


def spawn(key, fn, name=None):
    """在线程里跑 fn。返回是否真的启动了。"""
    if not enabled():
        return False
    if not _acquire(key):
        _log("skip %s（已有刷新在跑）" % key)
        return False

    def _run():
        started = time.time()
        error = None
        try:
            result = fn()
            _log("ok %s %.1fs %s" % (key, time.time() - started,
                                     str(result)[:80]))
        except Exception as e:
            error = "%s: %s" % (type(e).__name__, str(e)[:120])
            _log("fail %s %s" % (key, error))
        finally:
            _release(key, error)

    t = threading.Thread(target=_run, name=name or ("refresh-" + key), daemon=True)
    t.start()
    _log("start %s" % key)
    return True


def spawn_collect(key, argv):
    """用子进程跑采集脚本。长时间任务不占主线程，进程退出也能继续。"""
    if not enabled():
        return False
    if not _acquire(key):
        _log("skip %s（已有采集在跑）" % key)
        return False

    script = os.path.join(ROOT, "v9_真实数据接入", "collect.py")
    cmd = [sys.executable, "-u", script] + list(argv)
    try:
        proc = subprocess.Popen(
            cmd, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=(os.name != "nt"),
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            if os.name == "nt" else 0)
        _log("spawn %s pid=%s" % (key, proc.pid))

        def _wait():
            error = None
            try:
                proc.wait(timeout=600)
                rc = proc.returncode
                _log("done %s rc=%s" % (key, rc))
                if rc == 3:
                    error = "上游返回 0 条（机场代码无效或无该航线）"
                elif rc != 0:
                    error = "collect 退出码 %s（参数或网络问题）" % rc
            except Exception as e:
                error = "超时：%s" % e
                _log("timeout %s %s" % (key, e))
            finally:
                _release(key, error)

        threading.Thread(target=_wait, daemon=True).start()
        return True
    except Exception as e:
        _log("spawn-fail %s %s" % (key, e))
        _release(key)
        return False


def inflight():
    with _LOCK:
        return dict(_INFLIGHT)


def last_failure(key):
    """返回 (剩余冷却秒数, 原因) 或 None。"""
    with _LOCK:
        item = _FAILS.get(key)
    if not item:
        return None
    left = int(FAIL_COOLDOWN - (time.time() - item[0]))
    return (max(0, left), item[1])


def tail(n=20):
    try:
        with open(LOG, encoding="utf-8") as f:
            return f.read().splitlines()[-n:]
    except OSError:
        return []