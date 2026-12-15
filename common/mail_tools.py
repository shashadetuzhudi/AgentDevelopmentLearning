"""邮件工具：把 mailer 包装成模型可调用的工具。

危险级别是 effect：不可回滚，必须由预授权或人工确认放行。
"""

import mailer

FUNCS = {"send_email": lambda args: mailer.send(
    recipient=args.get("to"),
    subject=args.get("subject") or "(无主题)",
    body=args.get("body") or "",
    key=args.get("key"),
)}

TOOLS = [
    {
        "type": "function",
        "name": "send_email",
        "description": (
            "给用户发送邮件（不可回滚）。收件人必须在白名单内，超出会被直接拒绝。"
            "什么时候用：用户明确要求把结果/摘要发到邮箱，或定时任务的收尾动作。"
            "什么时候别用：用户只是让你展示内容、还没说要发时不要发；"
            "同一内容不要重复发送（系统按幂等键拦截）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "string", "description": "收件人邮箱；不填则发给自己"},
                "subject": {"type": "string", "description": "邮件主题，一行"},
                "body": {"type": "string", "description": "纯文本正文"},
                "key": {"type": "string",
                        "description": "幂等键（可选）。同一天同键只发一次，例如 rss-2026-12-15"},
            },
            "required": ["subject", "body"],
        },
    },
]