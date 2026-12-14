"""自由格式工具：模型写 SQL，本地 sqlite 只读执行。

被 chat.py 和 freeform_demo.py 共用。
没有 schema 兜底，所以把关全在这里：空 / 只读 / 单语句 / 行数 / 长度 / 异常。
"""

import sqlite3

MAX_ROWS = 20
MAX_CHARS = 2000

# 声明：注意没有 parameters，只有 format。输入是裸 SQL 文本。
SQL_TOOL = {
    "type": "custom",
    "name": "sql_query",
    "description": ("对内置表 revenue(quarter TEXT, amount REAL, currency TEXT) 执行一条只读 SQL。"
                    "输入就是 SQL 原文（例如 SELECT * FROM revenue），不要包成 JSON。"
                    "只支持 SELECT / WITH，一次一条。表里是四个季度的收入，币种不同："
                    "Q1 USD 2500000、Q2 EUR 2100000、Q3 GBP 1800000、Q4 JPY 380000000。"),
    "format": {"type": "text"},
}


def _make_db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE revenue (quarter TEXT, amount REAL, currency TEXT)")
    conn.executemany("INSERT INTO revenue VALUES (?,?,?)", [
        ("Q1", 2500000, "USD"),
        ("Q2", 2100000, "EUR"),
        ("Q3", 1800000, "GBP"),
        ("Q4", 380000000, "JPY"),
    ])
    conn.commit()
    return conn


DB = _make_db()


def sql_query(sql_text):
    """执行模型写的 SQL 原文。任何问题都变成一段错误字符串返回给模型。"""
    sql = (sql_text or "").strip().rstrip(";").strip()
    if not sql:
        return "错误：SQL 为空"
    if ";" in sql:                              # 只查开头不够，分号必须单独拦
        return "错误：一次只能执行一条语句"
    if not sql.upper().startswith(("SELECT", "WITH")):
        return "错误：只允许 SELECT / WITH，收到：%s" % sql[:60]
    try:
        cur = DB.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = cur.fetchmany(MAX_ROWS)
    except Exception as e:
        return "错误：SQL 执行失败（%s）" % e

    lines = [" | ".join(cols)] if cols else []
    lines += [" | ".join("" if v is None else str(v) for v in row) for row in rows]
    return ("\n".join(lines) if lines else "(无结果)")[:MAX_CHARS]