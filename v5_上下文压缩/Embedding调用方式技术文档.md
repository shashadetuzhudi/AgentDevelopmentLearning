# Embedding 调用方式技术文档

| 项 | 内容 |
|---|---|
| 定位 | 知识拓展：生产中 embedding 模型**怎么被调用**，不是"放在哪" |
| 版本 | 1.0 |
| 标注约定 | **【实测】** 本机验证过；**【估算】** 由已知数据推算；**【业界】** 通用做法 |
| 关联 | `上下文压缩技术文档.md`（检索用来做什么）、`common/rag_tool.py`（本项目实现） |

---

## 1. 四种调用方式

| 方式 | 形态 | 典型场景 | 主要代价 |
|---|---|---|---|
| **① 进程内库** | `model.encode(texts)` 直接 import | 单机小应用、脚本、Notebook | 内存独占；换模型要重启业务进程；GPU 只能被一个进程用 |
| **② HTTP 服务** | 独立进程 + REST | **绝大多数生产系统** | 多一跳网络；要管超时、重试、健康检查 |
| **③ 批处理作业** | 离线跑 Spark/Ray/Batch，写向量库 | 海量语料建库 | 只适合离线，不能服务在线查询 |
| **④ 藏在数据层** | ES `inference`、Vespa / Milvus 内置 | 已有搜索或向量库的团队 | 模型选择受平台限制 |

### 1.1 选型判据

| 情况 | 选 |
|---|---|
| 单机、单进程、语料小 | ① |
| 多个服务共用一个模型 / 一块 GPU | ② |
| 百万级文档一次性建库 | ③ |
| 已用 ES / pgvector | ④ |
| 无 GPU、访问稀疏 | 托管 API（本质是 ②，别人替你运维） |
| 需要严格延迟 SLA | ② + 查询缓存 + 降级兜底 |

---

## 2. 方式② 的协议细节

### 2.1 三种常见端点

| 实现 | 端点 | 请求体 | 备注 |
|---|---|---|---|
| OpenAI 兼容 | `POST /v1/embeddings` | `{"model","input":[...],"encoding_format"}` | 最通用；托管 API、vLLM、llama.cpp 新版都支持 |
| TEI（HF Text Embeddings Inference） | `POST /embed` | `{"inputs":[...],"truncate","normalize"}` | Rust 实现，动态批处理，自建常用 |
| llama.cpp（旧版） | `POST /embedding` | `{"content":"单条"}` | 只支持单条；核心细节见 2.4 |

### 2.2 请求与响应样例（OpenAI 兼容）

```http
POST /v1/embeddings
Content-Type: application/json

{
  "model": "qwen3-embedding-0.6b",
  "input": ["第一段文本", "第二段文本"],
  "encoding_format": "float"
}
```

```json
{
  "object": "list",
  "data": [
    {"object": "embedding", "index": 0, "embedding": [0.0123, -0.0456, "..."]},
    {"object": "embedding", "index": 1, "embedding": ["..."]}
  ],
  "usage": {"prompt_tokens": 37, "total_tokens": 37}
}
```

### 2.3 批量的真实约束

批量不是越大越好，受两条限制：

| 限制 | 来源 | 表现 |
|---|---|---|
| `max_batch_tokens` | 服务端参数（TEI `--max-batch-tokens`、llama.cpp `-b` / `-ub`） | 超限返回 **400 / 413** |
| 显存/内存 | `batch × seq_len × hidden × dtype` | OOM 或被迫逐条处理 |

**【实测】** llama.cpp 下 `-c 512 -b 2048` 时，16 条 × 627 字符的请求直接返回 `400 Bad Request`；改成 `-c 8192 -b 8192 -ub 1024` 后同样的请求成功。

**工程做法**：客户端不要假设批大小，遇到 400 就**二分重试**直到单条：

```python
def embed_batch(texts):
    try:
        return http_embed(texts)
    except HTTPError as e:
        if e.code == 400 and len(texts) > 1:
            mid = len(texts) // 2
            return embed_batch(texts[:mid]) + embed_batch(texts[mid:])
        raise
```

### 2.4 池化与归一化归谁做

三件事必须在**同一条链路**上一致，否则索引与查询不在同一空间：

| 环节 | 谁负责 | 本机参数 |
|---|---|---|
| 池化（mean / cls / **last**） | 服务端 | `--pooling last`（Qwen3-Embedding 必须 last） |
| 归一化（L2） | 服务端或客户端 | `--embd-normalize 2`（默认即 2） |
| 重复归一化 | 客户端再做一次 | **无害**（单位向量再归一化仍是自身），但说明职责不清 |

**【实测】** 服务返回 1024 维、L2 范数 = 1.0000，说明已归一化。

---

## 3. 索引侧与查询侧：参数几乎相反

生产里通常拆成两个部署，或同一服务两套优先级队列。

| 维度 | 索引侧（offline） | 查询侧（online） |
|---|---|---|
| 批量 | 64~256 | 1 |
| 超时 | 30~300 秒 | 1~3 秒（p99 100ms 量级） |
| 重试 | 随便重试（幂等、可断点续跑） | 有限重试，必须能降级 |
| 失败影响 | 建库变慢 | 用户当场看不到结果 |
| 资源 | 吃满 CPU/GPU | 留余量、优先级高 |
| 吞吐目标 | tokens/秒 | 请求数/秒 |

**【实测】** 本项目 431 个片段、batch 16，单批 27.4 秒，全量约 12.3 分钟（CPU + Q8 量化）。同一批数据用 transformers fp32 + 4 线程是 14.5 分钟——**量化在这台机器上只带来约 15% 的提速**，真正的瓶颈是 CPU 的 prompt 处理能力。

---

## 4. 六个工程细节

| # | 细节 | 做法 | 不做会怎样 |
|---|---|---|---|
| 1 | **连接复用** | HTTP keep-alive + 连接池（`requests.Session` / `http.client`） | 每次新建 TCP，Windows 上积 TIME_WAIT，几十 ms 额外开销 |
| 2 | **超时分级** | 连接 1s；读超时查询 3s、索引 300s | 查询链路等到 120s 才降级 |
| 3 | **重试** | 只重试 5xx 与超时，指数退避 + 抖动；4xx 不重试 | 参数错误被反复重试；瞬时抖动直接失败 |
| 4 | **并发上限** | 客户端信号量（如 8）；服务端队列满返回 429/503 | 把服务打爆，所有请求一起超时 |
| 5 | **健康检查与降级** | 启动探 `/health`；不可用降级 BM25 | 服务没起也不提示，功能静默变差 |
| 6 | **模型热更新** | 蓝绿两实例；**新模型建新索引**，切换指针 | 原地换模型复用旧索引 → 检索全错且不报错 |

第 6 条是"换模型必须重建索引"的**结构性解法**：不是靠人记得，而是让索引与模型绑在一起，换模型就是新建一份。

---

## 5. 缓存层

| 缓存对象 | 位置 | 收益 |
|---|---|---|
| 查询 embedding | Redis / 内存 LRU，key = `hash(model + text)` | 热门问题免一次推理 |
| 文档向量 | 向量库 | 一次算完，永不再算 |
| 检索结果 | 应用层，TTL 数十秒~数分钟 | 高并发下省 ANN 查询 |

**【业界】** "embedding 服务 QPS 很高但 GPU 利用率很低"，常见原因就是没有查询缓存。

---

## 6. 本项目当前实现与差距

### 6.1 调用链

```
chat.py ──► tools.execute ──► rag_tool.search_docs
                                  │
                                  ├─ 索引：common/rag_index/（chunks + vectors.f32 + meta）
                                  ├─ 查询编码：POST http://127.0.0.1:8788/v1/embeddings
                                  └─ 相似度：暴力点积（431 × 1024，毫秒级）
```

启动方式：

```powershell
F:\AI\llama.cpp\cpu\llama-server.exe -m F:\AI\models\Qwen3-Embedding-0.6B-Q8_0.gguf `
  --embeddings --pooling last --embd-normalize 2 `
  --port 8788 -c 8192 -b 8192 -ub 1024 -np 4
```

### 6.2 索引护照（本项目特有）

`meta.json` 记录 `count / dim / pooling / normalize / fingerprint / built_at`。查询时代码比对四项，不一致则**拒绝使用该索引**：

```
维度不符：索引 4096，配置 1024
模型改变：索引 Qwen3-Embedding-0.6B-Q8_0.gguf|645000000，当前 Qwen3-Embedding-8B-Q8_0.gguf|8500000000
```

这是对"换模型忘重建导致静默错误"的结构性防御。

### 6.3 目前的差距

| 缺 | 影响 | 何时补 |
|---|---|---|
| 连接复用 | 每次查询新建 TCP | 查询频率上升后 |
| 无重试 | 服务抖一下即降级 | 上生产前 |
| 查询缓存 | 重复问题重复算 | QPS 上升后 |
| 向量库（HNSW/IVF） | 万级以上片段变慢 | 语料上万时 |
| 批量建库的断点续跑 | 中断需从头再来 | 语料很大时 |

---

## 7. 一句话

> **生产里 embedding 的标准调用是"独立 HTTP 服务 + 批量请求 + 连接复用 + 查询缓存"；索引侧与查询侧的参数几乎相反；而"换模型"从来不是改配置，是"新建一份索引"的运维动作。**

---

## 附录：三种形态的对照卡

| | 进程内库 | HTTP 服务 | 批处理 |
|---|---|---|---|
| 延迟 | 最低（无网络） | +1 跳（本地 <5ms，跨机 10~50ms） | 不适用在线 |
| 部署 | 跟业务一起 | 独立扩缩容 | 定时任务 |
| 换模型 | 重启业务 | 重启服务（可蓝绿） | 改作业参数 |
| 多服务共享 | ✗ | ✓ | ✓（产出物共享） |
| 资源隔离 | ✗ | ✓ | ✓ |
| 适用规模 | 单机、小语料 | 在线系统 | 百万级建库 |