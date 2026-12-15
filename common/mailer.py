"""邮件发送：SMTP + 收件人白名单 + 幂等 + 干跑。

三条硬约束（都在代码里，不靠提示词）：
    1. 收件人必须在白名单——否则直接拒绝，不做"询问"
    2. 同一幂等键只发一次——重试不会重复投递
    3. dry_run 时只打印不发送——上线前先看内容

授权码来源优先级：环境变量 → config.local.ini（本地文件，不入库）。
"""

import json
import os
import smtplib
import time
from email.header import Header
from email.mime.text import MIMEText

import configparser

from config import MAIL, ROOT

STATE_DIR = os.path.join(ROOT, "state")
SENT_FILE = os.path.join(STATE_DIR, "mail_sent.json")
LOCAL_CFG = os.path.join(ROOT, "config.local.ini")


def auth_code():
    """优先环境变量，其次本地私有配置文件。"""
    code = os.environ.get(MAIL.get("auth_code_env") or "QQ_MAIL_AUTH_CODE", "").strip()
    if code:
        return code
    if os.path.exists(LOCAL_CFG):
        cfg = configparser.ConfigParser()
        cfg.read(LOCAL_CFG, encoding="utf-8")
        return cfg.get("mail", "auth_code", fallback="").strip()
    return ""


def allowlist():
    return [x.strip().lower() for x in (MAIL.get("to_allowlist") or "").split(",") if x.strip()]


def _load_sent():
    try:
        with open(SENT_FILE, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _mark_sent(key):
    data = _load_sent()
    today = time.strftime("%Y-%m-%d")
    data.setdefault(today, []).append(key)
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(SENT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def sent_today():
    return len(_load_sent().get(time.strftime("%Y-%m-%d"), []))


def already_sent(key):
    return key in _load_sent().get(time.strftime("%Y-%m-%d"), [])


# ── 发送 ────────────────────────────────────────────────────

def _login(smtp, user, code):
    """显式用 AUTH LOGIN，便于拿到服务端的 535 原文（默认会先试 PLAIN，QQ 会直接断连）。"""
    import base64
    try:
        codeResp, resp = smtp.docmd("AUTH", "LOGIN")
        if codeResp != 334:
            return "AUTH LOGIN 被拒（%s）%s" % (codeResp, resp[:160].decode("utf-8", "replace"))
        codeResp, resp = smtp.docmd(base64.b64encode(user.encode()).decode())
        if codeResp != 334:
            return "用户名被拒（%s）%s" % (codeResp, resp[:160].decode("utf-8", "replace"))
        codeResp, resp = smtp.docmd(base64.b64encode(code.encode()).decode())
        if codeResp != 235:
            return "%s %s" % (codeResp, resp[:240].decode("utf-8", "replace"))
        return None
    except Exception as e:
        return "登录异常：%s" % e


def send(recipient, subject, body, key=None, dry_run=None):
    """返回 dict：{ok, ...} 或 {error}。"""
    recipient = (recipient or MAIL.get("user") or "").strip().lower()
    if recipient not in allowlist():
        return {"error": "收件人不在白名单：%s（允许：%s）" % (
            recipient, "、".join(allowlist()) or "无")}

    quota = int(MAIL.get("daily_quota") or 0)
    if quota and sent_today() >= quota:
        return {"error": "今日发信已达上限（%d/%d），明天再发或调高 [mail] daily_quota" % (
            sent_today(), quota)}

    key = key or "%s|%s|%s" % (time.strftime("%Y-%m-%d"), recipient, subject[:60])
    if already_sent(key):
        return {"skipped": True, "reason": "同一幂等键今日已发送", "key": key}

    is_dry = MAIL.get("dry_run", True) if dry_run is None else dry_run
    if is_dry:
        return {"dry_run": True, "to": recipient, "subject": subject,
                "chars": len(body), "preview": body[:200]}

    code = auth_code()
    if not code:
        return {"error": "缺少授权码：设环境变量 %s，或写 config.local.ini 的 [mail] auth_code"
                         % (MAIL.get("auth_code_env") or "QQ_MAIL_AUTH_CODE")}

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = "%s <%s>" % (MAIL.get("user"), MAIL.get("user"))
    msg["To"] = recipient
    try:
        with smtplib.SMTP_SSL(MAIL.get("smtp_host"), int(MAIL.get("smtp_port") or 465),
                              timeout=25) as s:
            s.ehlo()
            err = _login(s, MAIL.get("user"), code)
            if err:
                return {"error": "登录失败：%s" % err}
            s.sendmail(MAIL.get("user"), [recipient], msg.as_string())
    except Exception as e:
        return {"error": "发送失败：%s" % e}

    _mark_sent(key)
    return {"sent": True, "to": recipient, "subject": subject,
            "today_count": sent_today(), "key": key}