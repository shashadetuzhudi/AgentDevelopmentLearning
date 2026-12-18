# 第十章 多 Agent 协作

把"一次问很多东西"的活拆给专职子 agent 并行干，主进程等结果再统一回答。

| 项 | 内容 |
|---|---|
| 入口 | `v10_多Agent协作/chat.py`（自 v7 复制，不改旧版本入口） |
| 新增 | `common/subagent.py`、`common/delegate_tools.py` |
| 子 agent | `flight` / `weather` / `hotel` / `trip` |
| 状态 | 已跑通：一次 `delegate` 派出 3 个子任务，并行返回 |
| 修复 | `delegate` 漏索引 → 新增 `tool_rag.ensure()`，无 embedding 时也能补 |

---

## 1. 为什么要拆

主对话一路背着自己的历史：压缩摘要、会话焦点、工具结果。

用户一次问"机票 + 天气 + 酒店"，如果都让主 agent 自己查：

| 问题 | 后果 |
|---|---|
| 三个领域的工具全塞进一个上下文 | 工具越多越容易选错 |
| 每一轮工具结果都留在主历史里 | 上下文膨胀，压缩更频繁 |
| 查询之间没有并行 | 三次串行 HTTP，延迟叠加 |

拆成子 agent 后：**上下文隔离 + 工具最小化 + 可并行**。

---

## 2. 结构

```
主 agent（orchestrator）
   │  工具：delegate(tasks=[{agent, task}, ...])
   ▼
子 agent 池（线程池并行）
   ├── flight   工具集 [find_flights]
   ├── weather  工具集 [get_weather]
   ├── hotel    工具集 [get_hotel_prices]
   └── trip     工具集 [trip_query, trip_detail]
   │
   ▼  各自返回 {agent, ok, answer, tools_used, input_tokens}
主 agent 汇总 → 组织回答
```

### 2.1 四个子 agent 的职责边界

| agent | 能干什么 | 不能干什么 |
|---|---|---|
| `flight` | 查航线、班次、价格 | 不查天气/酒店 |
| `weather` | 查某地某几天的预报 | 不做行程建议以外的发挥 |
| `hotel` | 查某城某区间的住宿 | 不查机票 |
| `trip` | 查用户自己的行程档案 | 不查外部数据 |

**边界写进各自的 instructions**，因为子 agent 看不到主对话，只能靠指令约束。

---

## 3. 五条设计约束

| # | 约束 | 实现 |
|---|---|---|
| 1 | **上下文隔离** | 子 agent 从空 `items` 开始，不带主对话历史 |
| 2 | **工具最小化** | 每个子 agent 只挂 1~2 个工具，减少误选 |
| 3 | **任务必须自足** | 主 agent 写 task 时要把城市/日期/人数都写进去 |
| 4 | **轮次上限** | 子 agent 默认 3 轮，防止单个子任务吃掉全局预算 |
| 5 | **失败不传染** | 子 agent 抛错只返回 `ok=false`，主 agent 继续 |

第 3 条最重要：**子 agent 看不到主对话**，所以

```
❌ "帮我查一下那趟的机票"        ← 子 agent 不知道"那趟"是哪趟
✅ "查洛阳到昆明 2026-12-23 出发、12-26 返程的航班，1 人"
```

---

## 4. 委派工具的形态

只给主 agent **一个** `delegate` 工具，而不是四个：

```json
{
  "tasks": [
    {"agent": "flight",  "task": "…"},
    {"agent": "weather", "task": "…"},
    {"agent": "hotel",   "task": "…"}
  ]
}
```

理由：工具越多越容易选错。一个入口 + 参数里说明"要谁干什么"，模型一次能派出多个。

### 4.1 兼容三种入参形态

模型实际会这样传（都遇到过）：

| 形态 | 例子 |
|---|---|
| 数组（正常） | `[{"agent":"weather","task":"…"}]` |
| JSON 字符串 | `'[{"agent":"weather","task":"…"}]'` |
| Python repr 字符串 | `"[{'agent': 'weather', 'task': '…'}]"` |

所以解析顺序是 `json.loads` → `ast.literal_eval` → 退化单任务。

---

## 5. 实测

### 5.1 三个子 agent 并行

```
任务：洛阳→昆明 12-23（返 12-26）/ 昆明 12-23 起 3 天天气 / 昆明 12-23~26 酒店

耗时 14.5s | ok=True | 子任务 3
  [flight]  ok=True tokens=2809 tools=['find_flights','find_flights']
  [weather] ok=True tokens=811  tools=['get_weather']
  [hotel]   ok=True tokens=891  tools=['get_hotel_prices']
统计：calls=3 tokens=4511 failures=0
```

### 5.2 主 agent 调度完整对话

```
用户：我下周三从洛阳去昆明玩三天，帮我看看机票、天气和酒店
  → delegate(tasks=[flight, weather, hotel])
  → 返回 {"ok":true,"count":3,"results":[...]}（2352 字符）
  → 主 agent 汇总成表格式答案
```

---

## 6. 踩到的四个坑

| # | 现象 | 原因 | 修法 |
|---|---|---|---|
| 1 | `delegate` 被拒："需要确认" | 未登记的工具默认 `effect`（fail-closed） | `tool_meta` 登记为 `read` |
| 2 | `delegate` 执行报"没有名为 delegate 的工具" | 只在 `ALL_TOOLS` 声明了，没注册进 `FUNCS` | v10 入口里 `tools.FUNCS.update(delegate_tools.FUNCS)` |
| 3 | 子 agent 崩溃 `'NoneType' has no attribute 'chat'` | `responses_loop.run` 需要 logs | 未传时用静默 logger |
| 4 | 任务派给了错的子 agent | 模型的 `tasks` 是 Python repr 字符串，`json.loads` 失败后退化成单任务 | 解析加 `ast.literal_eval` |

**第 2 条最隐蔽**：声明和执行是两套表。声明了不给执行器，模型看得见、调得动、一调就报"没有这个工具"。

---

## 7. 已知问题

| # | 问题 | 说明 |
|---|---|---|
| 1 | 主 agent 会重复查 | delegate 成功后它又自己调了一遍工具（可能觉得需要核实） |
| 2 | delegate 返回偏长 | 2352 字符，占主上下文；可考虑压缩成结构化字段 |
| 3 | 无成本上限 | 一次 delegate 可能派 3 个子 agent × 3 轮 × 各自上下文 |
| 4 | 子 agent 无记忆 | 每次从零开始，跨轮次不累积 |
| 5 | 未接评测 | 还没为多 agent 场景加用例 |

---

## 8. 下一步

| 优先 | 内容 |
|---|---|
| 1 | 在指令里明确"delegate 结果即最终数据，不要重复查询" |
| 2 | delegate 返回精简为 `{agent, 摘要, 关键字段}` |
| 3 | 给多 agent 加评测用例（Q09：三件事一次问，断言只调一次 delegate） |
| 4 | 子 agent 预算上限（总 token 封顶） |
---

## 配套脚本

| 脚本 | 用途 |
|---|---|
| `启动向量服务.cmd`（项目根） | 启动向量检索服务（端口 8788），幂等；已在跑会直接退出 |
| `v10_多Agent协作/rebuild_index.py` | 重建工具索引；服务不可用时会自动降级只补文本 |

重建索引后 `delegate` 会带上真向量，工具检索可正常召回它。

## 文档

| 文档 | 内容 |
|---|---|
| [章节总结.md](章节总结.md) | **通用技术总结**：问题定义、上下文隔离、三种拓扑、任务自足、失败模式、成本模型 |
| [踩坑指南.md](踩坑指南.md) | 本章 5 个坑（全在装配层）+ 排查顺序 |
| [技术原理.md](技术原理.md) | 为什么要拆、三种拓扑、任务自足、失败模式、成本模型 |
| [技术文档.md](技术文档.md) | 模块结构、接口、数据流、可见性、四个坑、扩展方法 |
| [使用示例.md](使用示例.md) | 可直接复制的命令、真实输出、怎么确认是子 agent 在干、排错 |