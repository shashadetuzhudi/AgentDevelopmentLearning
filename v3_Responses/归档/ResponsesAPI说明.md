# Responses API 说明

> 写给自己的参考：它是什么、能干什么、本地 Agent 该怎么配。
> 标注规则：**【实测】** = 在本机打过这个端点并看到结果；**【待验证】** = 文档这么写，我还没验；**【推断】** = 从已见行为推的。
> 端点：`https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1/responses`（OpenAI 兼容模式）

---

## 一、它是什么

**一句话**：同一个模型，换了一套 HTTP 接口——输出从"一条消息"变成"一串有类型的 item"，并且允许**服务端自己执行工具**。

它和 Chat Completions 不是新旧替代，是两种交互模型：

| | Chat Completions | Responses |
|---|---|---|
| 端点 | `/chat/completions` | `/responses` |
| 你的输入 | `messages`（角色+内容） | `input`（item 数组，角色消息只是其中一种） |
| 模型的输出 | `choices[0].message` | `output`（item 数组） |
| 工具往返 | **必须**由客户端循环：执行→回填→再请求 | 托管工具由**服务端**内部完成；自定义函数仍由客户端执行 |
| 状态 | 无（全靠客户端） | 可选服务端保存（`store` / `previous_response_id`） |
| 用量 | `prompt/completion_tokens` | `input/output_tokens` + `cached_tokens` + `reasoning_tokens` + `tool_usage` |

**【实测】** 本机两个端点都能用，同一个模型（`qwen4-max`）两边表现一致。

---

## 二、它多了什么（功能表）

| 能力 | 是什么 | 对本项目的价值 | 状态 |
|---|---|---|---|
| **多态输出** | `output` 里每项都有 `type`：`reasoning` / `message` / `function_call` / … | 推理、工具调用、回答能分开看，日志更细 | **【实测】** |
| **托管工具** | `{"type":"web_search"}` 这种，服务端执行 | 搜索、代码沙盒不用自己实现 | **【实测】** 声明被接受；**真实搜索【待验证】** |
| **服务端多步** | 托管工具跑几圈，你只收一次响应 | 轮数从 N 降到 1~2 | 【推断】 |
| **引用/产物** | 搜索结果带引用，代码执行带文件 | "来源"和"图"有地方挂 | 【待验证】 |
| **服务端状态** | `store:true` + `previous_response_id` | 不用每次重发历史 | 【待验证】 |
| **细粒度用量** | `cached_tokens` / `reasoning_tokens` / `tool_usage` / `billing` | 成本能算清，缓存有没有命中看得见 | **【实测】** `cached_tokens`、`reasoning_tokens` |
| **结构化输出** | `text.format` 指定 JSON Schema | 结果可直接进程序 | 【待验证】 |

---

## 三、三个核心结构

### 3.1 `input`：你发过去的东西

数组，元素可以是：

| item 类型 | 形状 | 谁产生 |
|---|---|---|
| 角色消息 | `{"role":"user","content":"…"}` | 你 |
| 上次的 output item | 原样搬回来 | 服务端（你只是搬运） |
| `function_call_output` | `{"type":"function_call_output","call_id":"…","output":"…"}` | 你（本地执行完） |

**关键理解**：`input` 不是"聊天记录"，是"这次请求要模型看到的所有 item"。**你想控制模型看到什么，就是控制这个数组**——这就是我们能做消融实验的地方。

### 3.2 `output`：模型给你的东西

**全部是 item，没有一个是"裸字符串"。** 实测见过的：

| `type` | 里面有什么 | 你要做什么 |
|---|---|---|
| `reasoning` | 推理内容 / `summary` | 可原样回传，也可丢弃 |
| `message` | `content:[{"type":"output_text","text":"…"}]` | 取文本给用户 |
| `function_call` | `call_id` / `name` / `arguments`(字符串) | **本地执行**，再补一条 `function_call_output` |
| `web_search_call` | 搜索查询 / 结果元信息 | 不用做什么，读它 |
| `code_interpreter_call` | 代码、执行结果 / 文件 id | 同上 |

**【实测】** 一次两轮工具调用里看到的 item 序列：

```
round=1  items = reasoning, function_call
round=2  items = function_call
round=3  items = reasoning, message
```

### 3.3 `call_id`：请求与结果的唯一配对凭据

```
模型给：  {"type":"function_call", "call_id":"call_abc", "name":"calculate", "arguments":"{\"expression\":\"2+2\"}"}
你回：    {"type":"function_call_output", "call_id":"call_abc", "output":"4"}
```

**`call_id` 必须原样对上。** 少了或错了 → 400，或模型认为工具没执行、再调一遍。

---

## 四、请求字段规范（本地 Agent 用得到的部分）

```json
{
  "model": "qwen4-max",
  "instructions": "系统提示词，等价于 system",
  "input": [ ...item 数组... ],
  "tools": [ ...工具声明... ],
  "tool_choice": "auto",
  "store": false,
  "temperature": 0.1,
  "max_output_tokens": 800
}
```

| 字段 | 必填 | 作用 | 我们的用法 | 状态 |
|---|---|---|---|---|
| `model` | ✅ | 模型名 | 从 `config.ini` 读 | **【实测】** |
| `input` | ✅ | item 数组；缺了直接 400 | 全量成对重发 | **【实测】** |
| `instructions` | ⬜ | 系统提示词，比塞一条 system item 干净 | 用 | **【实测】** |
| `tools` | ⬜ | 工具声明数组 | `RESP_TOOLS` | **【实测】** |
| `tool_choice` | ⬜ | `auto` / `none` / 指定某工具 | 用默认 `auto` | 【待验证】 |
| `store` | ⬜ | 是否让服务端保存这次响应 | **`false`**，状态只在自己这边 | **【实测】** 接受 |
| `previous_response_id` | ⬜ | 接上一次响应，省得重发 | **不用**（见第六节） | 【待验证】 |
| `temperature` / `top_p` | ⬜ | 采样 | 暂不传，走默认 | 【待验证】 |
| `max_output_tokens` | ⬜ | 输出上限 | 暂不传 | 【待验证】 |
| `text.format` | ⬜ | 结构化输出 | 暂不用 | 【待验证】 |

**缺 `input` 的真实报错【实测】**：

```json
HTTP 400
{"error":{"type":"InvalidParameter","message":"Missing required parameter: 'input'."}}
```

> 这条报错很有用：它证明 `/responses` 端点**存在且在认真校验**——发错地方是 404，不是这个。

---

## 五、`tools` 声明规范（最要紧的一节）

### 5.1 两种形态

**① 自定义函数（你实现）**——注意是**扁平的**，`name`/`description`/`parameters` 直接在外层：

```json
{
  "type": "function",
  "name": "calculate",
  "description": "计算数学表达式，支持 + - * / % ** 和括号。需要做算术时用，不要自己心算。",
  "parameters": {
    "type": "object",
    "properties": {
      "expression": {"type": "string", "description": "纯数学表达式，例如 (100-30)/2"}
    },
    "required": ["expression"]
  }
}
```

> ⚠️ **和 Chat Completions 的唯一硬差别**：那边是 `{"type":"function","function":{...}}`，这边是 `{"type":"function","name":...}`。**多套一层会报错或不生效。**
> 我们的转换就一行：
> ```python
> RESP_TOOLS = [dict(type="function", **spec["function"]) for spec in TOOLS]
> ```

**② 托管工具（服务端实现）**——只写类型，不写实现：

```json
{"type": "web_search"}
{"type": "code_interpreter", "container": {"type": "auto"}}
```

**【实测】** `{"type":"web_search"}` 声明被接受（200 OK），但真实搜索行为【待验证】。
`code_interpreter` 的 `container` 参数形态【待验证】，可能还有可选参数（超时、内存）。

### 5.2 混用

```json
"tools": [
  {"type": "function", "name": "get_capital_coords", "...": "..."},   ← 本地执行
  {"type": "web_search"},                                              ← 服务端执行
  {"type": "code_interpreter", "container": {"type": "auto"}}          ← 服务端执行
]
```

同一份 `output` 里会同时出现 `function_call`（**你**执行）和 `web_search_call` / `code_interpreter_call`（**服务端已执行**）。客户端只处理前者：

```python
calls = [o for o in output if o.get("type") == "function_call"]
```

### 5.3 函数工具的字段规范

| 字段 | 规矩 | 写错的后果 |
|---|---|---|
| `type` | 恒为 `"function"` | 声明被忽略 |
| `name` | 小写+下划线，与本地分发表一致 | 收到 `function_call` 但查不到 → 100% 失败 |
| `description` | **三段式：做什么 / 什么时候用 / 什么时候别用** | 该调不调，或乱调 |
| `parameters.type` | 恒为 `"object"` | 参数被包成数组，必错 |
| `parameters.properties[].type` | 必须写 | 类型不稳（`10` 还是 `"10"`） |
| `required` | 只写真正必填的 | 漏写→模型不传；多写→模型**编造值** |
| 参数 `description` | 给单位、格式、示例 | 粒度错（`北京` vs `北京市朝阳区`） |
| 复杂 JSON Schema（`$ref` / `oneOf`） | **不要用** | 兼容性未验证；用扁平子集最稳 |

> 这一节和 `设计文档/05_工具规范.md` 是同一套规矩，那边写得细，这边只列差异。

---

## 六、多轮状态：三种模式，我们选最笨的那个

| 模式 | 怎么发 | 优点 | 缺点 |
|---|---|---|---|
| **A 无状态全量**（我们用） | 每次发完整 `input` + `store:false` | 状态100%在自己手里，可投影、可回放、可做消融 | 每轮重发，输入 token 涨 |
| B 服务端接续 | 只发新增 item + `previous_response_id` | 省 token | 历史在对方手里，**投影权丢失**，回放不了 |
| C 服务端存全量 | `store:true`，靠 `conversation` | 代码最短 | 最不可控 |

**选 A 的理由**：这是 `设计文档/01` 原则一「状态唯一，上下文是可重建的投影」的直接要求。选 B 的话，你上一轮做的消融实验全部做不了，因为"发什么"由服务端决定。

**A 的代价【实测】**：同一个三问会话，输入 token 587 → 906 → 1506，逐轮上涨。这就是"上下文重复付费"，只能靠缓存和压缩缓解——而缓存已经在自动生效（见第七节）。

---

## 七、用量与计费字段

**实测的 `usage` 结构**：

```json
{
  "input_tokens": 420,
  "input_tokens_details": {"cached_tokens": 256, "cache_write_tokens": 0},
  "output_tokens": 81,
  "output_tokens_details": {"reasoning_tokens": 24},
  "total_tokens": 501
}
```

| 字段 | 含义 | 备注 |
|---|---|---|
| `input_tokens` | 本次输入总量 | 对应 Chat Completions 的 `prompt_tokens` |
| `cached_tokens` | **命中缓存的部分** | **【实测】** 出现 256 / 256 / 512 → 稳定前缀被缓存了 |
| `output_tokens` | 输出总量 | **包含** `reasoning_tokens` |
| `reasoning_tokens` | 其中用于推理的 | **【实测】** 24 / 0 / 7，同一任务三次调用不一样 |
| `tool_usage` | 托管工具用量 | 字段存在【实测】，内容与计费规则【待验证】 |
| `billing` | 计费信息 | 字段存在【实测】，内容【待验证】 |

**三个实际影响**：

1. **缓存是自动的**，不用你做前缀标记。省 token 的第一杠杆（稳定前缀）天然成立。
2. **`reasoning_tokens` 计不计费要确认**——它已经在 `output_tokens` 里，如果单独计价会重复算。
3. **托管工具大概率不走 token 额度**（`web_search` 按次、`code_interpreter` 按时长）。`tool_usage` / `billing` 是唯一线索，做实验前先读它们对账。

---

## 八、错误与陷阱

### 8.1 会遇到的报错

| 现象 | 原因 | 处理 |
|---|---|---|
| `400` `Missing required parameter: 'input'` | 没传 input | 检查 item 数组非空 |
| `400` 说某个 tool 的 `function` 字段不认识 | 用了 Chat Completions 的嵌套形状 | 改成扁平 |
| `400` 说 `call_id` 找不到对应项 | `function_call_output` 的 id 对不上，或漏了 | 严格用模型给的 `call_id` |
| `401` | key 错/过期 | 换 key |
| `429` | 限流或额度 | 退避；查控制台 |

### 8.2 八个坑

| # | 坑 | 后果 |
|---|---|---|
| 1 | 把 `tools` 写成 Chat Completions 的嵌套形状 | 声明静默失效，模型永远不调 |
| 2 | `function_call_output` 漏 `call_id` | 400，或模型重复调用 |
| 3 | 丢掉 `reasoning` item 后模型行为变了却没记录 | 回放对不上（我们目前允许丢，但要记日志） |
| 4 | 用 `previous_response_id` 还想做投影实验 | 做不了，历史在服务端 |
| 5 | 托管工具的 `web_search_call` 混进 `function_call` 处理分支 | 本地 dispatch 找不到工具名 |
| 6 | 拿 `usage.prompt_tokens` 读 Responses 的响应 | 永远 0（字段名叫 `input_tokens`） |
| 7 | 认为 `output_text` 顶层字段总有值 | 有时为空，得从 `output[].content[]` 里取 |
| 8 | 用 `code_interpreter` 却以为文件在本地 | 文件在服务端容器，只有 `file_id` |

### 8.3 一个容易忽略的设计后果

**托管工具会削弱"状态唯一"**：容器里的文件、`previous_response_id` 后面的历史，都不在你的 `items` 里。真要可回放，就得把**响应里所有 item 原样落盘**（我们已经在做：`logs/raw_v3_*.jsonl` 的 `response` 行）。

---

## 九、我们的落地约定（v3 现状）

| 环节 | 约定 | 代码位置 |
|---|---|---|
| 端点 | `config.ini` 的 `base_url` + `/responses` | `v3_Responses/chat.py` |
| 工具定义 | 复用 v2 的 `TOOLS`，运行时转扁平 | `RESP_TOOLS` |
| 本地执行 | 适配成 v2 的 `tool_calls` 形状后交给 `execute` | `run_tool()` |
| 对话状态 | 一个 `items` 列表，全量重发 | `run()` |
| 日志 | `request` 全量 / `response` 全量 / `tool` / `tool_usage` | `Logs.raw()` |
| 日志位置 | **`v3_Responses/logs/`**（自己的目录） | `Logs(tag="v3", log_dir=HERE/logs)` |
| token | 兼容两种字段名 | `Logs.add()` |

**加一个托管工具需要改的**：

```python
RESP_TOOLS += [{"type": "web_search"}]
```

循环、日志、token 统计都不用动。**但控制台不会打印它的调用**（它不经过 `execute`），要看就去翻 `raw_v3_*.jsonl` 里的 `response` 行。

---

## 十、自检清单

新建一个 Responses 客户端时，按这个顺序验：

- [ ] `POST /responses` 缺 `input` → 应该 400（证明端点对）
- [ ] 单轮纯文本问答 → 拿到 `message` item
- [ ] 声明一个 function → 模型返回 `function_call`
- [ ] 回 `function_call_output` → 拿到最终 `message`，`call_id` 对得上
- [ ] 两轮工具 → 第 2 次请求 `input` 里能看到上一轮的 items
- [ ] `usage.input_tokens_details.cached_tokens` 非 0（证明前缀缓存生效）
- [ ] `store:false` 下多轮仍正常（证明真的是无状态）
- [ ] 加一个托管工具 → 200，且 `output` 里出现对应 `*_call` item

---

## 附：与 Chat Completions 逐项对照

| 维度 | Chat Completions | Responses |
|---|---|---|
| 输入 | `messages[]` | `input[]`（item 数组） |
| 系统提示 | `{"role":"system"}` | `instructions` 字段，或 system item |
| 工具声明 | `{"type":"function","function":{…}}` | `{"type":"function", name, description, parameters}` |
| 模型要工具 | `message.tool_calls[]` | `output[]` 里 `type=="function_call"` |
| 交回结果 | `{"role":"tool","tool_call_id":…}` | `{"type":"function_call_output","call_id":…}` |
| 取答案 | `message.content`（字符串） | `output[].content[].text`（要去 type 里捞） |
| 推理可见性 | 带 `tool_calls` 时 `content` **恒空**（本模型） | **`reasoning` 独立 item** |
| 用量字段 | `prompt/completion_tokens` | `input/output_tokens` + 明细 |
| 服务端状态 | 无 | `store` / `previous_response_id` |
| 托管工具 | 无 | `web_search` / `code_interpreter` / … |

> **一句话记法**：Chat Completions 是"一问一答 + 你自己跑工具"；Responses 是"发一串 item、收一串 item，工具可以在对面跑"。