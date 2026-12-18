"""重建工具索引（含 v10 的 delegate），用于向量服务恢复后生成真向量。

用法：先启动向量服务，再运行
    python v10_多Agent协作\\rebuild_index.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(BASE, "common"))

import delegate_tools          # noqa: E402
import rag_tool                # noqa: E402
import tool_rag                # noqa: E402
import tools                   # noqa: E402

ALL = ([dict(type="function", **s["function"]) for s in tools.TOOLS]
       + delegate_tools.TOOLS)

print("工具总数：%d" % len(ALL))

vec, err = rag_tool.embed_query("索引自检")
print("向量服务：%s" % ("OK（dim=%d）" % len(vec) if vec else "不可用 → %s" % err))

if not vec:
    ok, msg = tool_rag.ensure(ALL)
    print("降级补索引：%s（%s）" % (ok, msg))
    sys.exit(1)

result = tool_rag.build(ALL, force=False)
print("build 结果：%s" % (result,))
print("一致性：%s" % (tool_rag.check_sync(ALL)[1],))
print("统计：%s" % (tool_rag.stats(),))

names, how = tool_rag.select_tools("帮我同时查机票和酒店", ALL)
print("抽样检索：%s | 方式：%s" % (names[:4], how))