# v7 长期记忆

差旅助手的记忆层：**摘要负责找，原文负责答，结构化负责数**。

---

## 本章解决什么

| 问题 | 表现 | 解法 |
|---|---|---|
| **P1 会话内过长** | 历史累积超过上下文预算 | 投影压缩：丢推理项、保留最近 N 轮、旧轮次并入摘要（复用 v5） |
| **P2 跨会话失忆** | 新会话不知道旧会话发生过什么 | 三层：会话摘要索引 + 结构化事实 + 原文检索 |

本章同时把 agent **收窄为差旅助手**：领域明确，字段可枚举，才谈得上"准确"。

---

## 目录结构

```
v7_长期记忆/
├── README.md                      本文件
├── chat.py                        入口：人设、非差旅处理、自动入库
├── 章节总结.md                     技术总结（通用视角，11 节）
├── 长期记忆技术文档.md              设计：作用域、索引 vs 回答、验收
├── 长期记忆原理说明.md              为什么"记错"比"记不住"危险
├── 跨会话记忆数据结构设计.md         实体模型（参照外部设计稿）
├── 跨会话记忆数据结构设计_v0.1.docx  外部参照设计稿（原始文档）
├── 差旅数据结构.md                 对象 schema、状态机、修订链、抽取流程
├── 功能模块说明.md                 模块接口、集合一览、清空命令
├── 用例_日本五日游.md               三轮对话的完整调用链路与真实数据
└── 版本更迭日志.md                  v7.1 ~ v7.4.2 五次迭代记录
```

核心实现在 `common/`：

| 模块 | 职责 |
|---|---|
| `memory.py` | 会话索引、关键词/向量检索、轮次归一 |
| `trip_extract.py` | 抽取差旅实体（带出处校验）、生成交接卡 |
| `travel_store.py` | MongoDB 五集合读写、字段级 diff、JSON 兜底 |
| `travel_schema.py` | 枚举、金额最小单位、确定性 id、值校验 |
| `trip_tools.py` | 工具层：`trip_query` / `trip_detail` |

---

## 依赖

### 唯一新增依赖：pymongo

| 项 | 说明 |
|---|---|
| 包 | `pymongo`（含 `dnspython`） |
| 版本 | 4.20.3 / dnspython 2.9.2 |
| 安装位置 | 项目内 `.deps/`（已在 `.gitignore`） |
| 加载方式 | `travel_store._load_deps()` 自动把 `.deps` 加进 `sys.path` |

**为什么不直接 `pip install`**：部分受限环境里 pip 无法写临时目录（`Permission denied ... .whl.metadata`），
即使指定 `--target` 也会失败。可靠做法是**直接取 wheel 解包**：

```python
import io, json, os, urllib.request, zipfile

DEPS = r".deps"
for pkg, filename in [
    ("pymongo",   "pymongo-4.20.3-cp315-cp315-win_amd64.whl"),
    ("dnspython", "dnspython-2.9.2-py3-none-any.whl"),
]:
    meta = json.loads(urllib.request.urlopen(f"https://pypi.org/pypi/{pkg}/json").read())
    ver = meta["info"]["version"]
    url = next(f["url"] for f in meta["releases"][ver] if f["filename"] == filename)
    with zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(url).read())) as z:
        z.extractall(DEPS)
```

> wheel 文件名里的 `cp315` 对应 Python 版本，换解释器需换文件名。

### MongoDB

| 项 | 默认值 |
|---|---|
| 地址 | `mongodb://127.0.0.1:27017` |
| 库名 | `travelPlan` |
| 集合 | `trips` / `bookings` / `open_questions` / `change_events` / `summaries` |

配置在 `config.ini`：

```ini
[mongo]
enabled = true
uri = mongodb://127.0.0.1:27017
db = travelPlan
```

**连不上不会崩**：自动降级为 `state/travel_local/*.jsonl`，读写行为一致。

---

## 快速开始

```powershell
# 1. 确认 MongoDB 在跑
#    连接失败时仍可用，只是落到本地文件

# 2. 一次差旅对话（退出时自动入库）
python v7_长期记忆\chat.py --session trip-1 "下周三去东京 5 天，两个人，预算 10 万"

# 3. 看入库结果
python v7_长期记忆\chat.py --trips

# 4. 跨会话提问
python v7_长期记忆\chat.py --session q1 "我今年有几次行程？分别花了多少"
```

---

## 命令

| 命令 | 说明 |
|---|---|
| `--session <名字> "问题"` | 一次性提问（结束即入库） |
| `--session <名字>` | 进入交互式对话 |
| `--trips` | 列出已入库的差旅对象 |
| `--recall "查询"` | 直接检索历史会话原文（不走模型） |
| `--commit <会话>` | 手动把某个会话入库 |
| `--purge --yes` | 清空差旅库（整库删除，含空表） |
| `--workspaces` / `--workspace <名>` | 工作区（见 v6） |
| `--help` | 全部命令 |

---

## 数据模型速览

### 行程（`trips`）

```json
{
  "id": "t_0ba45f22b9",
  "title": "下周三起日本5天4晚双人游",
  "destination": {"city": null, "country": "日本"},
  "start_date": "2026-12-23",
  "end_date": "2026-12-27",
  "status": "planning",
  "budget": {"currency": "CNY", "total_amount_minor": 10000000,
             "unit_basis": "total", "payment_status": "unpaid", "derived": false},
  "travelers": [{"name": "本人", "relation": "self", "count": 1}],
  "assumptions": [],
  "dedupe_key": "日本|2026-12-23",
  "source": {"session_id": "trip-1", "quote": "我打算去日本玩", "asserted_by": "user"},
  "revision": 1
}
```

### 四条硬规则

| # | 规则 | 原因 |
|---|---|---|
| 1 | 金额存**最小单位**（分） | 避免浮点与单位混淆 |
| 2 | 每个字段带 `source`（会话 + 原文片段 + 断言者） | 抽错时能回溯 |
| 3 | 模型推测进 `assumptions`，不混进事实 | 假设 ≠ 用户确认 |
| 4 | 布尔三态：`true / false / null` | null = 未记录，不等于"否" |

### 状态机

```
planning → confirmed → in_progress → completed
     └──────── cancelled ────────┘
```

**只认显式证据**：用户明说或工具确认才推进；"出发日期已过"不会被自动判为 `completed`。

---

## 工具分工

| 工具 | 查什么 | 典型问题 |
|---|---|---|
| `trip_query` | 结构化事实 | "去年去了几次东京" |
| `trip_detail` | 单次行程细节（预订/费用/未决/变更） | "那趟付定金了吗" |
| `recall` | 历史会话原文 | "当时是怎么说的" |

三者都是 `read` 级，免审批。**计数类问题必须走结构化**，检索永远数不准。

### 会话焦点（v7.6）

每轮结束后记录「当前在说什么」，下一轮注入首条 user 消息（**不放 instructions**，避免破坏缓存）：

```
【当前关注】纽约，2027-03-09 ~ 2027-03-13（trip_id=t_2027_biz_nyc）。
『它 / 这趟 / 那趟』指这一趟，不要再去查别的行程。
【上一轮结果集】共 3 条（trip_id：…）。用户说『都 / 这些 / 一共』时指这一组，不是全部行程。
```

三个槽位：

| 槽位 | 指向 | 触发词 |
|---|---|---|
| `current` | 单趟 | 它 / 这趟 / 那趟 |
| `last_set` | 上一轮结果集 | 都 / 这些 / 一共 |
| `recent` | 近 3 天讨论过的 | 需要显式召回（未实现） |

**衰减**：连续 3 轮未提及 → 标记 stale；6 轮 → 清除；跨天 → 降级进 `recent`。

**推断来源**（按可靠性）：`focus_on` 显式声明 → 用户话里的城市/月份 → `trip_detail` 入参 → 唯一的 `trip_query`。

---

## 会话收尾做了什么

```
/exit
  ├─ trip_extract.commit_session()   抽实体 → 校验出处 → 写入五集合
  └─ trip_extract.commit_handoff()   生成交接卡 → summaries(scope=handoff)
```

**两次模型调用**，成本固定。抽不到的内容留空，不建空壳实体；模型自己的假设写入 `assumptions`。

---

## 已知限制

| # | 限制 |
|---|---|
| 1 | `bookings` 只在明确提到预订时才有；仅询价不会产生记录 |
| 2 | `change_events` 需重复抽取同一行程且值变化才触发 |
| 3 | `message_ids` 暂为空，出处只到原文片段一级 |
| 4 | `travelers` / `budgets` 内嵌在 trip 中，未独立成表 |
| 5 | 非差旅判定基于词表，可能误伤（已补指代词白名单） |
| 6 | 索引粒度是"会话 + 轮次"，尚未做块级向量索引 |
| 7 | 全部航班/酒店/汇率数据为**离线模拟**，不接真实接口 |

---

## 文档导航

| 想了解 | 看哪篇 |
|---|---|
| 整体技术视角、可迁移原则 | [章节总结.md](章节总结.md) |
| 为什么这么设计 | [长期记忆原理说明.md](长期记忆原理说明.md) |
| 具体字段与流程 | [差旅数据结构.md](差旅数据结构.md) |
| 实体模型与外部参照 | [跨会话记忆数据结构设计.md](跨会话记忆数据结构设计.md) / [\_v0.1.docx](跨会话记忆数据结构设计_v0.1.docx) |
| 代码接口 | [功能模块说明.md](功能模块说明.md) |
| 完整实例 | [用例_日本五日游.md](用例_日本五日游.md) |
| 改了什么、为什么改 | [版本更迭日志.md](版本更迭日志.md) |