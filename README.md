# 自建 Agent · 渐进式实现

> ## 结项说明
>
> **本项目到此为止。**
>
> 从 v1 的基础对话，到 v10 的多 agent 协作，agent 已经过多轮优化：会话持久化、
> 上下文压缩、长期记忆、评测体系、真实数据接入、多 agent 委派均已跑通并有基线。
>
> **最近十来个改动全部是装配层修补**（权限登记、执行表注册、索引同步、
> 参数解析、编码问题），没有一个引入新概念——**学习的边际效应已明显下降**。
>
> 继续在此项目上优化，是在同一处反复确认已知的事。后续将**按技术点拆分为独立项目**，
> 每章只回答一个有明确验收标准的问题：
>
> | 计划章节 | 要回答的问题 |
> |---|---|
> | 检索质量 | BM25 / 向量 / 混合，在本语料上的 recall@3、MRR、延迟差异；chunk 尺寸怎么选 |
> | 上下文工程 | 丢弃 / 摘要 / 分层索引，三种压缩策略在第几轮开始失效 |
> | Agent 攻击面 | 间接提示注入、工具返回投毒、越权调用，防御前后通过率 |
> | 单 agent vs 多 agent | 同一批任务的准确率与成本对照，什么条件下拆分才值得 |
>
> 三样东西作为基座带入新项目，不重建：**评测用例框架、可复现夹具、
> 数据源抽象（含降级链路）**。


一层一层往上加。每个版本一个文件夹，配置只有一份，放根目录。

```
config.ini                ← 只有一份，所有版本共用
sessions/                 ← 会话库（v4 与 v5 共用；一个会话一个 JSON）
应用场景故事.md            ← 六章时间线：每个设计决定是被什么麻烦逼出来的（先读这个）
common/                   ← 所有入口共用
    ├── config.py         ← 配置读取（唯一入口，支持环境变量覆盖）
    ├── tools.py          ← 工具注册与分派（汇总下列四组）
    ├── file_tools.py     ← read_file / write_file / list_dir / system_info（项目内沙箱）
    ├── travel_tools.py   ← 天气 / 网页搜索 / 航班（含中转）/ 酒店周价（模拟数据）
    ├── mock_data.py      ← 旅行工具的离线数据（改数据不改代码）
    ├── rag_tool.py       ← search_docs：文档检索（向量或 BM25 兜底）
    ├── tool_rag.py       ← 工具声明检索（增量索引，按工具名+指纹）
    ├── context.py        ← 上下文投影与切分（纯函数，不读写文件）
    ├── responses_loop.py ← Responses 对话循环（v3/v4/v5 共用：请求/工具分派/终止）
    ├── session_store.py  ← 会话存储与管理（含租约锁、pid 自愈）
    ├── sql_tool.py       ← 自由格式工具：sql_query + 六道校验
    ├── build_index.py    ← 建文档索引（llama-server 或 transformers）
    ├── rag_index/        ← 索引产物：chunks / vectors / meta + tools / tool_vectors / tools_meta
    └── logs.py           ← 双日志 + token 统计
v1_对话/chat.py           ← 只会说话（91 行）
v2_工具调用/               ← Chat Completions 入口
    ├── chat.py / agent.py / experiment.py
    ├── 实验结果.md        ← 五组消融实验的结论与数据
    ├── results/  logs/
v3_Responses/             ← Responses 入口
    ├── chat.py           ← 函数工具 + 自由格式工具 + 托管工具留痕
    ├── freeform_demo.py  ← 自由格式工具独立演示
    ├── 技术规范.md        ← 权威文档：三种工具形态 × 两个接口
    ├── 合并差异.diff      ← 合并时的完整对照
    ├── 归档/              ← 早期两份说明（已被技术规范取代）
    ├── 原始/chat.py       ← 抽公共循环前的原始入口（留档）
    └── logs/
v4_会话持久化/             ← 会话能力（不含工具检索与压缩）
    ├── chat.py           ← 入口：对话 + 新建/复制/归档/改摘要/锁
    ├── 功能设计说明.md     ← 目标、场景、数据结构、生命周期、命令规格
    ├── 核心模块设计.md     ← 模块划分、函数规格、时序、决策、测试点
    ├── 原始/chat.py       ← 抽公共循环前的原始入口（留档）
    └── logs/
v5_上下文压缩/             ← v4 会话能力 + 工具 RAG + 上下文压缩
    ├── chat.py
    ├── 上下文压缩技术文档.md / 上下文压缩实现说明.md
    ├── Embedding调用方式技术文档.md
    ├── 原始/chat.py
    └── logs/
v6_交互与安全/             ← 最新入口：流式 + 工具审批 + 预算硬约束
    ├── chat.py           ← 入口（--no-stream / --yes）
    ├── 技术文档.md         ← 三个特性的实现与验收
    ├── 原理说明.md         ← 为什么这么设计（信任问题的三种解法）
    ├── 功能模块说明.md      ← 模块职责、接口、配置、扩展点
    └── logs/
v7_长期记忆/               ← 设计稿（无代码，待 v6 稳定）
    ├── 长期记忆技术文档.md  ← 分类、数据结构、写入/读取、冲突、验收
    └── 长期记忆原理说明.md  ← 为什么"记错"比"记不住"危险
设计文档/                  ← 13 篇框架设计（归档）
```

---

## 怎么跑

```powershell
cd F:\DeepSeekProject\2026-12-10-自建Agent框架设计

# 对话（v2，Chat Completions）
python v2_工具调用\chat.py
python v2_工具调用\chat.py 100美元是多少人民币

# 对话（v3，Responses API）
python v3_Responses\chat.py
python v3_Responses\chat.py 100美元是多少人民币

# 对话（v6，最新：流式 + 审批 + 预算）
python v6_交互与安全\chat.py
python v6_交互与安全\chat.py --session work --no-stream

# 对话（v5：会话 + 工具检索 + 上下文压缩）
python v5_上下文压缩\chat.py
python v5_上下文压缩\chat.py --session work

# 对话（v4，仅会话能力）
python v4_会话持久化\chat.py                        # 新会话（自动命名）
python v4_会话持久化\chat.py --session work         # 接续 work
python v4_会话持久化\chat.py --session work "问题"   # 一次性提问
python v4_会话持久化\chat.py --list                 # 列出所有会话

# 五组消融实验（会打 ~18 次模型调用）
cd v2_工具调用
python experiment.py
```

`/exit` 退出，会打印本次 token 汇总和日志路径。配置读根目录 `config.ini`，也支持环境变量 `QWEN_API_KEY`。

---

## 结构：共用核心 + 两个入口

两个版本共用同一套工具、日志与配置，入口各自保留（因为两个接口的协议不同）。

| 位置 | 职责 | 被谁用 |
|---|---|---|
| `common/config.py` | 读 `config.ini`，环境变量可覆盖 | v2、v3 |
| `common/tools.py` | `calculate` / `convert_currency` 实现 + 声明 + `execute` 分派 | v2、v3 |
| `common/sql_tool.py` | `sql_query` 自由格式工具 + 六道校验 | v3（v2 可包成单字段 function） |
| `common/logs.py` | 原始日志 / 对话日志 / token 累计 | v2、v3 |
| `v2_工具调用/chat.py` | Chat Completions 入口 | — |
| `v3_Responses/chat.py` | Responses 入口 | — |

**三个纪律**：

1. **加工具只改 `common/`**，两个入口都不用动。
2. **日志目录由入口指定**（`Logs(log_dir=…)`），不写在 `common` 里，否则两个版本会混在一个目录。
3. **一份声明列表不跨接口投喂**——`function` 在两个接口里形状不同，`custom` 与托管的声明只存在于 Responses。详见 `v3_Responses/技术规范.md` 第 6、7 节。

---

## 关键设计：上下文是"算出来的"，不是"攒起来的"

`agent.py` 里这一条线是全部：

```python
class Session:
    def messages(self):        # ← 每次请求前现算
        msgs = [{"role":"system", "content": SYSTEM}]
        for turn in self.turns:
            msgs.append({"role":"user","content":turn["user"]})
            for r in turn["rounds"]:
                msgs.append(r["assistant"])                 # 它要过什么工具
                for res in r["results"]:
                    msgs.append({"role":"tool",
                                 "tool_call_id": res["call"]["id"],
                                 "content": res["result"]}) # 工具给了什么
        return msgs
```

**完整记录一直留着**（`session.turns`），**发出去的消息每次现算**。所以想在"发什么"上做实验，只要给这个函数加开关——循环、工具、日志一行都不用动。

这就是设计文档 01 里那条原则：**状态唯一，上下文是可重建的投影**。v1 是 append 式（攒起来），v2 改成了投影式（算出来）。

---

## v3：换上 Responses API

同一套对话和工具，只换接口形态。v3 只有 `chat.py` 一个新文件，工具与日志全部来自 `common/`。

| | v2 | v3 |
|---|---|---|
| 端点 | `/chat/completions` | `/responses` |
| 工具定义 | `{"type":"function","function":{…}}` | `{"type":"function", name, description, parameters}`（扁平，去掉一层） |
| 模型返回 | `message.tool_calls` | `output` 数组，item 有类型：`reasoning` / `message` / `function_call` |
| 交回结果 | `{"role":"tool","tool_call_id":…}` | `{"type":"function_call_output","call_id":…,"output":…}` |
| 状态 | 我们自己攒 `messages` | 同样自己攒 `items`（`store:false`，不用 `previous_response_id`） |
| 历史 | `Session.messages()` 投影 | 就是一个 `items` 列表，直接发 |

### 两个适配层，各三行

```python
RESP_TOOLS = [dict(type="function", **spec["function"]) for spec in TOOLS]   # 定义换形

def run_tool(item):                        # function_call → v2 的 execute 能吃的形状
    return execute({"id": item["call_id"],
                    "function": {"name": item["name"], "arguments": item["arguments"]}})
```

**这就是全部改动。** 将来加托管工具，只要在 `RESP_TOOLS` 里加 `{"type": "web_search"}`，不用写实现、不用改循环。

### 实测（真端点，qwen4-max）

| 问的 | 结果 |
|---|---|
| 2+2 等于几 | `calculate("2+2")` → 4，2 次调用 |
| 100 美元换人民币 | `convert_currency` → 710.00，2 次调用 |
| 300 欧元换人民币再除以 4 | 换汇 2316 → 计算 579，**3 次调用**（2 轮工具） |
| 多轮：先换 710，再"把刚才的结果乘以 2" | `calculate("710*2")` → 1420，跨轮引用成功 |

### 两个意外发现

**1. 这个端点自动做上下文缓存。** `usage.input_tokens_details.cached_tokens` 实测出现 256 / 256 / 512：

```
round=1 cached=256      round=2 cached=256      round=3 cached=512
```

这直接回答了 `设计文档/07` 里挂着的那个未知项：**稳定前缀（system + tools）确实被缓存了**，省 token 的第一杠杆生效。

**2. `reasoning` 是显式 item。** v2 的 Chat Completions 里，带 `tool_calls` 的 assistant 消息 `content` 恒为空；v3 的 `output` 里能看到 `reasoning` item，`usage` 里还有 `reasoning_tokens` 计数（实测 24 / 0 / 7）。

> 所以上次那个"空结论"的 `no_reasoning` 消融，**换到 v3 就真的可测了**——推理是独立 item，回传还是丢弃由你决定。

---

## v4：会话持久化

v3 的会话只在内存里，进程一停就没了。v4 把它落到盘上：**一个会话 = 一个 JSON 文件，内容就是那个 `items` 列表**。

```
sessions/work.json
{
  "name": "work",
  "updated": "2026-12-11 14:52:49",
  "archived": false,
  "summary": "汇率换算与算术问答，最终确认1+1=2。",
  "summary_at": "2026-12-11 14:51:14",
  "items": [ …全部输入项，原样… ]
}
```

**设计上没有任何新概念**：前面几轮一直在说「状态唯一，上下文是可重建的投影」，`items` 就是那个状态。所以持久化只是 `json.dump` + `json.load`，不做序列化转换、不引入数据库。

| 行为 | 实现 |
|---|---|
| 每轮结束就存 | `run()` 返回后立刻存盘，中途崩溃不丢已完成回合 |
| 退出再存一次 | `/exit` 时再写一遍，保证最后状态 |
| 只有对话才更新「最后更新」 | 改摘要、归档都不动时间戳，否则列表排序会被管理动作带偏 |
| 名字清洗 | 只保留字母数字与 `-` `_`，防止路径穿越 |
| 文件可读 | `indent=2`，可直接用记事本看/改 |
| 编码容错 | 读盘用 `utf-8-sig`，记事本存成带 BOM 也能读 |

### 会话管理命令

| 命令 | 作用 | 细节 |
|---|---|---|
| `--new [名字]` | 新建空会话并进入对话 | 重名自动加后缀 `-2` |
| `--list [all]` | 列出会话 | 默认不含归档；`all` 连归档一起列，状态列标「归档」 |
| `--copy <序号\|名字>` | 复制为新会话 | 新名 `demo-copy`；摘要追加「（副本1）」 |
| `--archive <序号\|名字>` | **归档，不删除** | 文件保留，仅从默认列表隐藏 |
| `--unarchive <名字>` | 取消归档 | 归档后序号会变，用名字最稳 |
| `--summary <序号\|名字> "文本"` | 改写摘要 | 手工改过之后就是「冻结」状态 |
| `--help` | 全部用法 | — |

**为什么删除改成归档**：会话文件是唯一状态，删了就不可恢复。归档只加一个 `"archived": true`，不移动、不打包、不删内容——要彻底删就直接删 `sessions/xxx.json`。

### 小结：首次对话后生成一次，之后冻结

| 时机 | 动作 | 成本 |
|---|---|---|
| 首次对话结束 | `ensure_summary()` 调一次模型 | 输入 ≈500 token，输出 ≤60 |
| 之后每一轮 | **不调用**，`summary` 已有值就直接返回 | 0 |
| 模型调用失败 | 退到本地摘句（首句 … 末句） | 0 |
| 需要改 | `--summary` 手工覆盖 | 0 |

- **只喂窗口**：首两条 + 末两条用户发言 + 最后一句回复，≤1500 字符，不喂全文。
- **不随对话变**：聊到 9 条还是 90 条，摘要都不动——这是刻意的，摘要是「索引标签」，不是「实时概览」；要看进展就读原会话。

实测：`demo` 首轮后生成「200欧元按离线演示汇率约合32991日元…」；手工改成「欧元换日元的演示对话（手工改的）」后再聊一轮（5 条 → 9 条），摘要**保持不变**。

### 并发保护：开两个窗口也不会互相覆盖

打开两个终端聊同一个会话，就是真实并发。没有保护时会发生两件事：**整轮对话被覆盖**、**读到写了一半的 JSON**。

| 措施 | 治什么 | 实现 |
|---|---|---|
| **原子写** | 读到半截文件 | 先写 `<file>.<pid>.tmp`，再 `os.replace` 覆盖 |
| **会话级租约锁** | 两个窗口互相覆盖 | `sessions/<name>.lock`，内含 `pid` + 时间戳 |
| **心跳续租** | 长会话被误判为过期锁 | 每轮对话刷新 `ts` |
| **快速失败** | 排队等待反而把冲突推迟 | 抢不到立即退出，退出码 `3` |
| **过期接管** | 进程崩溃后永久锁死 | 15 分钟无活动可接管，旧锁改名 `.stale` 留证 |
| **手动解锁** | 接管也不放心 | `--unlock <名字>` |

**哪些命令持锁**：对话、`--archive`、`--unarchive`、`--summary`。
**不持锁**：`--list`（只读，原子写已保证读到完整文件）、`--copy`（读源、写新名，名字唯一）。

锁粒度是**单个会话**——两个窗口聊不同会话互不影响。

**跨天接着聊的实测**（每次都是新进程）：

| 轮次 | 说法 | 模型动作 | 结果 |
|---|---|---|---|
| 1（进程 A） | 100 美元换成人民币 | `convert_currency` | 710.00 |
| 2（进程 B） | 把刚才换算的结果乘以 2 | `calculate("710*2")` | 1420 —— **读到了上一进程的结果** |
| 3（进程 C） | revenue 表里日元那行折成美元 | `sql_query` → `convert_currency` | 2,504,788.73 |

第 3 轮是混合场景：会话里已经有 9 条旧 item（含旧 `function_call_output`），新一轮照样能自由格式调用。

**代价**：`items` 只增不减，第 3 轮单次请求输入已到 3011 token。会话越长越贵——这是下一步该做上下文压缩的地方（`设计文档/04` 的降级阶梯）。

---

## v6：交互与安全

v5 能算、能记、能压，但用起来仍有三处不顺手。v6 一次解决三个"信任"问题，**只动交互层，数据模型不变**。

| 特性 | 解决 | 实现要点 |
|---|---|---|
| **流式输出** | 每轮黑屏 2~5 秒 | SSE 增量只用于显示；**状态取 `response.completed` 的完整响应**（与非流式同构），失败自动回退 |
| **工具审批闸门** | `write_file` 拿到就写 | 按"能否重放"分三级（`common/tool_meta.py`）：write 询问、effect 强制；**非交互环境一律拒绝**；拒绝以工具结果回传并带"不要重试" |
| **预算硬约束** | "0.3M 预算"只是打印 | 单次请求（估算 24k）+ 会话累计（真实 200k）两道闸，**拦截发生在发请求之前**，并回滚本轮提问 |
| **工作区与权限** | 能写哪、不可回滚操作怎么办 | 多工作区配置 + 三种模式（readonly/workspace/full）+ `agent.md` 规范注入 + **预授权**（白名单 + 配额 + 审计） |
| **邮件通道** | 不可回滚操作的真实落地 | QQ SMTP + 收件人白名单硬校验 + 幂等键 + 干跑；实测真发成功 |

```
[工具检索] 5/12（vector）
  [调用] get_weather({"city": "东京"})
  [结果] {...}
Qwen: 东京明天小雨，8~11℃……        ← 逐字流式打出
[tokens] 输入 7345 / 输出 116

  [需确认] 写文件 notes/x.md（12 字符）：……
  级别：write
  执行？[y/N]
```

实测：非交互写文件被拒且未落盘；`--yes` 放行成功；预算拦截时零 token 消耗。

### 工作区：怎么切换、怎么新建

```powershell
python v6_交互与安全\chat.py --workspaces            # 先看有哪些
python v6_交互与安全\chat.py --workspace rss         # 切换
python v6_交互与安全\chat.py --workspace rss --session daily "抓取订阅并发我邮箱"
```

```
名字           模式         预授权      路径
*main        workspace  -        F:\...\2026-12-10-自建Agent框架设计
 readonly    readonly   -        F:\...\workspaces\readonly
 rss         workspace  send_email F:\...\workspaces\rss
```

**新建工作区是手工三步**（刻意不做成命令——权限边界应当显式写进配置，而不是被一条命令悄悄创建）：

```ini
[workspace:myws]
path = workspaces/myws          ; 相对项目根或绝对路径
mode = workspace                ; readonly | workspace | full
rules = agent.md                ; 规范文件名
preauth =                       ; 允许自动执行的 effect 工具，逗号分隔
quota_per_day = 0               ; 预授权每日上限
```

1. 上面这段加进 `config.ini`
2. 建目录 `workspaces\myws\`，放一份 `agent.md`（会被读进系统提示，≤4000 字）
3. `--workspaces` 确认出现 → `--workspace myws` 进入

**三种模式**：

| 模式 | 写文件 | effect 工具 |
|---|---|---|
| `readonly` | 一律拒绝 | 仍需确认 |
| `workspace` | 工作区内免审批，区外询问 | 命中 preauth 才自动 |
| `full` | 任意路径 | 命中 preauth 才自动 |
### v7 章末材料

| 文档 | 内容 |
|---|---|
| [章节总结](v7_长期记忆/章节总结.md) | **通用技术总结**：问题定义、手段分类、两条路线、三层架构、八条数据原则、评测与十二条反模式 |
| [用例：日本五日游](v7_长期记忆/用例_日本五日游.md) | 三轮对话的完整调用链路与真实存取数据 |
| [版本更迭日志](v7_长期记忆/版本更迭日志.md) | v7.1 ~ v7.4.2 五次迭代 |
| [跨会话记忆数据结构设计](v7_长期记忆/跨会话记忆数据结构设计.md) | 实体模型与实现状态 |
| [差旅数据结构](v7_长期记忆/差旅数据结构.md) | 对象 schema、状态机、抽取流程 |
文档：[章节总结](v6_交互与安全/章节总结.md)、[技术文档](v6_交互与安全/技术文档.md)、[原理说明](v6_交互与安全/原理说明.md)、[功能模块说明](v6_交互与安全/功能模块说明.md)、[工作区与权限](v6_交互与安全/工作区与权限.md)、[收尾清单](v6_交互与安全/收尾清单.md)。

---

## v7：长期记忆

v6 之后的下一个方向。**只出文档，不写代码**——因为记忆抽取要挂在"一轮何时结束"这个事件上，而 v6 刚改了它。

| 文档 | 内容 |
|---|---|
| [长期记忆技术文档](v7_长期记忆/长期记忆技术文档.md) | 三类记忆、fact 数据结构（含 source/confidence/status）、写入与读取时机、白名单 key、冲突与衰减、接口草案、验收标准 |
| [长期记忆原理说明](v7_长期记忆/长期记忆原理说明.md) | 为什么"记错"比"记不住"危险、抽取式 vs 检索式、注入位置对缓存的影响、与压缩的 token 冲突 |

一句话结论：**先保证"不会记错"（白名单 + 来源 + 置信阈值 + 一键清空），再追求"记得多"。**

---
## v8：评测

把过去散落在对话里的"结论"升级成可重复的基线。

| 层级 | 数量 | 需要模型 | 内容 |
|---|---|---|---|
| component | 11 | 否 | 工具完整性、索引一致、金额单位、出处校验、字段降级、轮次归一、检索含结论、权限矩阵、存储清空、差旅判定、秘密扫描 |
| system | 2 | 是 | 工具配额用尽仍给结论、库空时说"没查到" |

```powershell
python v8_评测\runner.py            # 离线 11 条，约 1 秒，0 成本
python v8_评测\runner.py --online   # 含系统级 2 条
```

**当前结果**：23/23 通过（组件 12 / 系统 3 / 质量 8），质量用例平均覆盖率 96%。
退出码非 0 即失败，可直接做 CI 门禁。

文档：[README](v8_评测/README.md)、[章节总结](v8_评测/章节总结.md)（通用技术总结）、[踩坑指南](v8_评测/踩坑指南.md)（14 个真实坑）、[技术文档](v8_评测/技术文档.md)、[实现说明](v8_评测/实现说明.md)、[手动测试报告](v8_评测/手动测试报告_20261217.md)。

---
## 五组消融实验（详见 `v2_工具调用/实验结果.md`）

同一个四币种汇总任务，五组条件各最多 5 轮：

| 条件 | 轮数 | 换汇 | 计算 | 答对 | 输入 tok |
|---|---|---|---|---|---|
| baseline | 4 | 3 | 2 | ✓ | 3,151 |
| no_reasoning | 4 | 3 | 2 | ✓ | 3,065 |
| no_tools_def | 1 | 0 | 0 | ✗ | 124 |
| no_observations | 4 | 6 | 0 | ✗ | 3,114 |
| no_history | 5 | **15** | 0 | ✗ | 2,275 |

**三条最值得记住的**：

1. **删掉工具返回值**（`no_observations`）：模型把同样 3 个换汇又调了一遍，因为"看不见换出了多少"。调用记录不是信息，返回值才是。
2. **删掉历史**（`no_history`）：每轮从零开始，五轮 15 次换汇，零进展。**输入 token 最省，产出为零。**
3. **删掉工具定义**（`no_tools_def`）：模型没有编汇率，而是反问用户要——省了 96% 输入 token，但任务失败。

`no_reasoning` 与基线完全一致：**该模型在 `tool_calls` 旁边不输出推理文本**（`content` 恒空），这条消融在本模型上退化为对照。

---

## token 统计

每轮问答后打一行：

```
[tokens] 输入 3151 / 输出 661 / 合计 3812（4 次调用）
```

数字取服务端 `usage`，累计到会话结束。**没做账本**——现在只需要"能看见花了多少"。

---

## 两个日志

每次运行生成一对，时间戳相同（实验时带组名前缀）：

```
logs/raw_baseline_20261210_162319.jsonl    原始日志：一行一个 JSON
logs/chat_baseline_20261210_162319.md      对话日志：人能直接读
```

| 文件 | 内容 | 什么时候看 |
|---|---|---|
| `raw_*.jsonl` | `request`（完整 messages + tools）/ `response`（message + usage）/ `tool`（call + result） | 想知道"它到底收到了什么" |
| `chat_*.md` | 你问的、它调了什么工具、它答了什么、token | 想快速翻一天聊了什么 |

key 不在日志里（在请求头，没记）。

---

## 工具清单（11 个 function + 1 个 custom）

| 工具 | 干什么 | 实现 | 危险级 |
|---|---|---|---|
| `calculate` | 算数学表达式 | 先卡字符集（只允许数字和 `+ - * / % ( )`），再 `eval` | read |
| `convert_currency` | 货币换算 | 7 币种固定汇率字典 | read |
| `read_file` | 读项目内文本文件 | 沙箱 + 4000 字符上限 | read |
| `write_file` | 写项目内文本文件 | 覆盖写，20000 字符上限 | **write** |
| `list_dir` | 列目录 | 最多 50 条，带大小与修改时间 | read |
| `system_info` | 时间/系统/磁盘 | 标准库直取，**不执行命令** | read |
| `search_docs` | 项目文档检索 | BM25 或 Qwen3 向量（见下） | read |
| `get_weather` | 城市天气 | **模拟数据**，按城市+日期确定性生成 | read |
| `web_search` | 网页搜索 | **模拟数据**，命中关键词返回预置片段 | read |
| `find_flights` | 航班查询 | **模拟航线**，无直飞时自动给出中转方案 | read |
| `get_hotel_prices` | 酒店价格 | **模拟房价**，按房型 × 周一到周日 | read |
| `sql_query`（custom） | 写 SQL 查内存表 | 自由格式工具，六道校验 | read |

**旅行工具的数据全部在 `common/mock_data.py`**（8 个城市、12 条直飞航线、房型倍率、周内价格系数）——改数据不动工具代码。`convert_currency` 的汇率同样是模拟固定值。

**没有通用 shell**。命令的副作用无法在参数层面判定是只读还是写入，分级模型会直接失效；`system_info` 用标准库实现，覆盖"问时间/磁盘/系统"这类真实需求。

### 上下文管理（`common/context.py`）

模型上限 1M、输出 128K，但**本项目自设 0.3M 预算**——超过 0.3M 的会话在真实产品里已经该分拆了。

```ini
[context]
limit_tokens = 300000      # 自设预算
compress_ratio = 0.75      # 达到 75% 才考虑压缩
warn_ratio = 0.90          # 达到 90% 红字提醒
keep_turns = 6             # 压缩后保留最近 6 个完整轮次
```

**压缩不是每轮都做**，触发要同时满足两条：

| 条件 | 判据 |
|---|---|
| 用量达阈值 | `last_input_tokens ≥ 300000 × 75% = 225,000` |
| 当天没继续会话 | 会话 `updated` 不是今天（即上一次活动在昨天或更早） |

满足则在**用户下次打开会话时**压缩一次（用户看不到过程，只看到"含历史摘要"）。

**三种手段，按代价排序**：

| 手段 | 代价 | 说明 |
|---|---|---|
| S2 丢弃 `reasoning` item | 0 | 无配对要求、无事实损失 |
| S3 保留最近 6 个**完整轮次** | 0 | 切点必须落在轮次边界，不能切开调用/回传配对 |
| S8 更早轮次并入滚动摘要 | 一次模型调用 | 结果缓存在 `context_summary`，游标在 `context_cursor` |

**红线提醒**：用量 ≥90% 时在终端打红字（Windows 下先开 VT 处理），提示"即将到达极限"。

**磁盘永不改写**：`items` 只追加，压缩只影响"这一轮发什么"，`context_*` 三个字段记录摘要与游标。要恢复原文，删掉 `context_summary` 即可。

**实测**（构造 8 轮 / 230,000 token / 昨天活动的会话）：

```
[压缩] 6 条历史已并入摘要（达阈值且已跨天，原 230000 token）
上下文：346 / 300,000 token（0.1%），含历史摘要
```

### 工具 RAG（`common/tool_rag.py`）

工具声明是**每轮都要重发**的固定开销：11 个工具全量发送约 1,800 token/次，工具越多越容易选错。检索负责粗筛（N→K），模型负责精筛（K→1）。

| 项 | 实现 |
|---|---|
| 索引 | `rag_index/tools.json` + `tool_vectors.f32`（每工具一篇"名称+描述+参数说明"） |
| 检索 | 当前用户输入 → 向量 Top-K；失败退 BM25 |
| 发送 | `Top-K ∪ tool_always`；索引缺失时**退回全量**，功能不受影响 |
| 建索引 | `python common\tool_rag.py`（增量） |
| 增量规则 | 按工具名做键 + 文本指纹：只编码新增/改动，自动剔除已删除 |
| 配置 | `[rag] tool_rag / tool_top_k / tool_always` |

**实测（同一问题、两个新会话）**：

| 配置 | 发送工具 | 输入 token（2 次调用） |
|---|---|---|
| `tool_rag = false` | 12/12 | 4,554 |
| `tool_rag = true` | 5/12 | **2,690（−41%）** |

选择质量实测 7/7 首选正确（航班 / 天气 / 计算 / 签证 / 酒店 / 写文件 / 文档检索）。

### 文件沙箱（`common/file_tools.py`）

| 规则 | 实现 |
|---|---|
| 只允许项目目录以内 | `realpath` 之后比前缀，`..` 与符号链接失效 |
| 拒绝凭据与状态 | `config.ini`、`sessions/`、`__pycache__` 一律拒绝 |
| 读有上限 | 默认 4000 字符，返回 `truncated` 标记 |
| 写有上限 | 20000 字符，自动建父目录 |
| 二进制拒绝 | 检测到 `\x00` 即返回错误 |

### 文档检索（`common/rag_tool.py`）

模型与索引路径全部来自 `config.ini` 的 `[rag]` 段（环境变量可覆盖）。

```ini
[rag]
mode = auto                                    # auto / bm25 / vector
backend = http                                 # http = llama-server；local = transformers
server_url = http://127.0.0.1:8788/v1/embeddings
model_path = F:\AI\models\Qwen3-Embedding-0.6B-Q8_0.gguf
model_dim = 1024                               # ↓ 这三项构成「索引护照」
pooling = last
normalize = true
index_dir = common\rag_index
```

启动服务并建索引：

```powershell
# 1. 起 embedding 服务（-c/-b 给足，否则批量请求会 400）
F:\AI\llama.cpp\cpu\llama-server.exe -m F:\AI\models\Qwen3-Embedding-0.6B-Q8_0.gguf `
    --embeddings --pooling last --embd-normalize 2 `
    --port 8788 -c 8192 -b 8192 -ub 1024 -np 4

# 2. 建索引（系统 python 即可，不需要 torch）
python common\build_index.py
```

| 项 | 说明 |
|---|---|
| 语料 | 项目内 `.md`（跳过 `logs/`、`sessions/`、`归档/`），实测 22 个文档 → 431 个片段 |
| 切块 | 按标题分段，超 600 字再切，重叠 80 字 |
| 向量 | `Qwen3-Embedding-0.6B-Q8_0`，**last-token pooling + L2 归一化**，1024 维 |
| 查询 | `auto`：有向量用向量、失败降 BM25 并写明原因；`vector`：失败即报错 |
| 依赖 | http 路径零依赖；local 路径需要 `venv311` 的 torch |

**索引护照**：`meta.json` 记 `dim / pooling / normalize / 模型指纹`，查询时与配置比对，不一致**拒绝使用**并提示重建——不静默降级到 BM25。

> **两个实测坑**：① CPU 上 `torch` 默认线程数 = 核数，小批量时调度开销压过收益（32 线程 10 分钟只编码几十片），设 `set_num_threads(4)` 恢复；② llama.cpp 默认 `-c 512 -b 2048` 撑不住 16 条 × 627 字符的批量，直接 400，需把 `-c/-b` 提到 8192。

---

## 出问题看这里

| 现象 | 怎么办 |
|---|---|
| `还没填 API key` | 根目录 `config.ini` 的 `[qwen]` 段填 `api_key` |
| `HTTP 401` | key 不对/带空格 |
| `HTTP 400` + `Model not exist` | 改 `config.ini` 的 `model` |
| 模型只说话不调工具 | 工具 `description` 太窄，改 `tools.py` |
| token 一直是 0 | 端点没返回 `usage`，看 `raw_*.jsonl` 的 response |
| 实验某组报错 | 看 `logs/raw_<组名>_*.jsonl` 里的 `error` 行 |

---

## 下一步

现在相当于设计文档里的 M1 收尾。按 `设计文档/10_需求清单与路线图.md`，往下是三件事，按性价比排：

1. **无进展检测**——实验里 `no_history` 空转 5 轮、`no_observations` 重复调 3 次，这两种在真实使用中就是浪费额度
2. **工具结果整形**——等第一个"读文件"工具进来再谈，现在两个工具的结果都很短
3. **状态落盘**——现在关掉就没了

**但先别急**。实验已经暴露了一个更基础的问题：模型会重复调用（`no_observations` 里 3 次换汇调了两遍）。真实场景里如果某个工具一直报错，它会不会也这样循环？这个值得单独测一次。

## v9：真实数据接入

把模拟数据换成真实 API，同时保留模拟作为兜底。

| 数据 | 来源 | 状态 |
|---|---|---|
| 汇率 | frankfurter（免 key）/ exchangerate-api（备用） | 真实 |
| 天气 | open-meteo（免 key）/ QWeather（备用） | 真实 |
| 航班 | Apify actor 采集快照 | 真实（按城市对采集） |
| 酒店 | Apify actor 采集快照 | 真实（按城市采集） |

**核心设计**：不新增工具，只替换工具内部的数据源（provider 层），mock 作为最后一层兜底。
每条返回都带 `source` / `asof` / `stale` / `mock`，**降级必须自报**。

文档：[README](v9_真实数据接入/README.md)、[数据资产与刷新机制](v9_真实数据接入/数据资产与刷新机制.md)、
[真实接入踩坑记录](v9_真实数据接入/真实接入踩坑记录.md)。

---

