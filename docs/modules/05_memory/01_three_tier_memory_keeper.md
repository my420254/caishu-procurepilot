# 05_memory：三层记忆架构与 `MemoryKeeper` 全景剖析

> **文件归属**：[`src/agent/memory/__init__.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/__init__.py)、[`types.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/types.py)、[`config.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/config.py)、[`namespaces.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/namespaces.py)、[`run_config.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/run_config.py)、[`prompts.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/prompts.py)、[`scoring.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/scoring.py)、[`extractor.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/extractor.py)、[`keeper.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/keeper.py)
> **联动模块**：[`WarmMemoryMiddleware`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares/warm_memory.py)、[`MemoryUpdateMiddleware`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares/memory_update.py)、[`MemoryConsolidationMiddleware`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares/memory_consolidation.py)、[`memory_tools.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/memory_tools.py)
> **模块定位**：ERP 智能采购助手的跨会话长期记忆中枢，负责偏好抽取、双时态冲突消解、WARM 高信号注入、COLD 按需 BM25+ 召回与周期性遗忘治理。
> **推荐阅读顺序**：记忆子系统核心基石（建议配合 [Agent 工具与 HITL 剖析](../06_tools_mcp/01_agent_tools_and_hitl.md) 阅读）

---

## 一、架构定位与选型考量：为什么自研轻量三层记忆，而不是上向量库或黑盒记忆框架？

在智能采购助手这类高并发、重工具调用的生产场景里，把所有历史对话一股脑塞进 `system_prompt` 会瞬间撑爆上下文窗口，而完全依赖在线向量检索又会带来额外基础设施和不可控的语义误召回。本模块在设计时做出了以下四个明确的工程取舍：

### 1. 三层冷热分治：HOT / WARM / COLD 职责切分
- **HOT 层（当前会话热态）**：由 LangGraph Checkpointer（P7 迁移后为 `AsyncPostgresSaver`）托管当前 `thread_id` 的完整消息轨迹，不在本模块内部重复维护。
- **WARM 层（常驻高信号注入）**：仅容纳**当前有效语义记忆**（如稳定图表/格式/币种/语言偏好）与**最近 7 天内的 `max_warm_episodes`（默认 5 条）情节摘要**。每轮模型调用前由 `WarmMemoryMiddleware` 刷新进系统提示词占位符 `<!-- LIVE_USER_MEMORY -->`（并截断到 4000 字符上限），保证模型“不问也记得”用户偏好。
- **COLD 层（按需检索归档）**：容纳超龄情节记忆（> 7 天）、所有程序性规则（`procedural`）以及已被用户新偏好取代的历史语义版本（`invalidated_at != None`）。不进 `system_prompt`，仅当用户提及“上次”“之前那家供应商”时由模型显式调用 `read_memory` 工具打捞。

### 2. 为什么不用向量库（pgvector / Milvus）而用纯标准库 BM25+？
源码 [`scoring.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/scoring.py#L1-L7) 直接阐明了选型判断：
- **候选集量级匹配**：采购助手场景下，单用户的 COLD 记忆规模在**几百条**量级（受 `max_episodes=200` 等上限治理），无需引入外部 Embedding API 或向量索引引擎。
- **零外部依赖与可解释性**：纯 Python 标准库（`math` + `re`）实现中英混合分词与 BM25，零额外网络延迟、零模型账单；打分拆解为文本相关度、新鲜度、访问频次与置信度四维加权，能清晰解释“为什么召回这一条”。

### 3. 默认零 LLM 调用的确定性规则抽取
- 传统记忆框架（如 Mem0 类方案）每轮结束都要再调一次大模型做 Facts Extraction，直接让单轮交互延迟翻倍且成本飙升。
- 本模块在 [`extractor.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/extractor.py#L1-L8) 默认采用**确定性规则抽取**（`llm_extraction_enabled=False`），从最近消息窗口与工具调用参数里毫秒级提取偏好和情节摘要；仅当显式开启 `MEMORY_LLM_EXTRACTION=1` 时才叠加 `llm_extract_preferences`，且失败自动回退到规则抽取。

### 4. Store 鸭子类型解耦与单一写入口（Single Writer）
- `src/agent/memory` **不强依赖 `langchain` 或数据库驱动**，只要求外部 `store` 提供 `get / put / search / delete` 四个方法。因此既能挂载生产环境的 [`PostgresKVStore`](file:///home/yang/ERP-AGENT-open-source/src/api_view/postgres_store.py#L58-L160)（P7 已替代早期注释中提到的 MongoDB），也能在离线测试 [`test_memory_layer.py`](file:///home/yang/ERP-AGENT-open-source/src/test/test_memory_layer.py) 中注入纯内存 `FakeStore` 完成 34 项纯单测。
- **统一写入口原则**：[`MemoryUpdateMiddleware`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares/memory_update.py)、[`MemoryConsolidationMiddleware`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares/memory_consolidation.py) 与 [`memory_tools.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/memory_tools.py) 全部通过 `MemoryKeeper` 操作 Store，彻底根除多方直接写同一键导致的“整键覆盖丢字段（P0 Bug）”。

---

## 二、模块文件全景与核心数据模型

### 1. 全量文件职责矩阵

| 文件 | 核心职责 | 关键导出 / 核心符号 |
| :--- | :--- | :--- |
| [`__init__.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/__init__.py) | 包门面与公共 API 暴露 | `MemoryKeeper`, `MemoryConfig`, `MemoryItem`, 命名空间函数 |
| [`types.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/types.py) | 记忆条目模型、双时态与生命周期计算 | `MemoryItem`, `SEMANTIC`/`EPISODIC`/`PROCEDURAL`, `now_iso()` |
| [`config.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/config.py) | 分层、淘汰、打分权重与提取环境变量配置 | `MemoryConfig`, `DEFAULT_MEMORY_CONFIG` |
| [`namespaces.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/namespaces.py) | Store 四层命名空间规范与单向投影约定 | `semantic_ns`, `episodic_ns`, `procedural_ns`, `legacy_preferences_ns` |
| [`run_config.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/run_config.py) | 安全读取 LangGraph 运行时 `thread_id` | `current_thread_id()` |
| [`prompts.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/prompts.py) | 主 Agent 系统提示词与三层记忆使用规范 | `MAIN_SYSTEM_PROMPT`, `MEMORY_USAGE_PROMPT` |
| [`scoring.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/scoring.py) | COLD 层检索分词、BM25 与四维综合排序 | `tokenize()`, `bm25()`, `combined_score()`, `rank()` |
| [`extractor.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/extractor.py) | 偏好关键词/工具实体抽取与情节摘要生成器 | `extract_preferences()`, `summarize_episode()`, `llm_extract_preferences()` |
| [`keeper.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/keeper.py) | 读写门面：双时态冲突消解、合并、检索与遗忘 | `MemoryKeeper`, `STABLE_PREFERENCE_KEYS`, `_LAST_SWEEP` |

### 2. 核心数据模型：`MemoryItem`（定义于 [`types.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/types.py#L50-L221)）

每条记忆在 Store 中以可序列化 `dict` 存储，通过 `MemoryItem.from_dict()` 还原时对脏数据（非 dict、空 content、非法数值类型）静默返回 `None` 或安全默认值，绝不因历史脏记录炸毁主流程：

```python
@dataclass
class MemoryItem:
    id: str                         # 存储主键（sem_<12hex> / ep_<thread_id> / rule_<slug>）
    type: str                       # "semantic" | "episodic" | "procedural"
    content: str                    # 记忆正文内容
    summary: str = ""               # 摘要（用于 WARM 注入与检索展示）
    key: str = ""                   # 语义记忆的逻辑冲突键（如 preferred_chart_type）
    tags: List[str]                 # 分类标签（preference / episode / rule / task_type）
    entities: List[str]             # 关联实体列表
    source: Dict[str, Any]          # 溯源元数据（如 thread_id / migrated / tools）
    confidence: float = 0.6         # 置信度（规则偏好 0.8 / 显式 remember 0.9 / 迁移 0.6）
    evidence: str = ""              # 触发该记忆的原始证据片段

    # --- 双时态（Bitemporal）控制字段 ---
    valid_from: str = ""            # 生效时间（微秒 ISO 时间戳）
    invalidated_at: Optional[str] = None  # 被新值取代的失效时间（非空即沉入 COLD）
    supersedes: Optional[str] = None      # 指向取代本记录的新记录 ID

    # --- 生命周期与治理字段 ---
    created_at: str = ""            # 创建时间（now_iso 微秒精度）
    updated_at: str = ""            # 最近更新时间
    last_accessed_at: str = ""      # 最近被检索命中或 touch 的时间
    access_count: int = 0           # 被访问/重复确认次数（参与 COLD 召回加权）
    ttl_days: Optional[int] = None  # 过期天数（情节默认 90 天，语义/程序默认 None 不过期）
```

> **设计亮点：`store_key` 与 `key` 刻意分离**（[`types.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/types.py#L164-L172)）  
> 语义记忆的 `key` 是**逻辑冲突键**（如 `preferred_chart_type`），而写入 Store 的物理主键 `store_key` 恒为唯一的 `self.id`（`sem_<hex>`）。这样当用户把“柱状图”改口成“饼图”时，新版本不会在物理层直接覆盖旧版本，旧版本得以保留并打上 `invalidated_at` 与 `supersedes` 指针。反之，情节记忆使用 `ep_<thread_id>` 作为 `id`，天然保证同一会话多轮结束重复归档时的幂等更新。

### 3. 命名空间规范（定义于 [`namespaces.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/namespaces.py#L33-L63)）

- `("memories", <user_id>, "semantic")`：用户级稳定事实（偏好、显式 `remember` 事实）。
- `("memories", <user_id>, "episodic")`：用户级情节归档（`ep_<thread_id>`）。
- `("memories", <user_id>, "procedural")`：用户级经验/流程规则（`rule_<slug>`）。
- `("memories", "org", "policies")`：预留的组织级只读策略命名空间。
- `("user-preferences", <user_id>)`：历史遗留偏好命名空间（键为 `"preferences"`）。现已降级为 **WARM 层单向投影缓存**，由 `MemoryKeeper.merge_preferences()` 单向同步写入，供 [`precompute_agent_context`](file:///home/yang/ERP-AGENT-open-source/src/agent/main_agent.py#L135-L176) 兼容读取，禁止反向回写覆盖语义记忆本体。

---

## 三、`MemoryKeeper` 与核心算法深挖

### 1. 分层判定算法：`MemoryItem.tier()`（[`types.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/types.py#L194-L208)）

给定当前时间 `now` 与配置 `warm_episode_days`（默认 7 天），任一条目的归属层遵循严格确定性判定：
1. 若 `not item.is_valid(now)`（即 `invalidated_at` 非空，或 `ttl_days` 已到期）→ 统一沉入 **`COLD`**（历史留档，不注入提示词）。
2. 若 `type == "semantic"` → 进入 **`WARM`**（有效语义偏好常驻注入）。
3. 若 `type == "episodic"` → 当 `age_days(now) <= 7` 时处于 **`WARM`**，超过 7 天自动沉入 **`COLD`**。
4. 若 `type == "procedural"` → 恒处于 **`COLD`**（防止将大量过程规则无脑塞进系统提示词，仅按需检索）。

### 2. 确定性规则抽取流水线（[`extractor.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/extractor.py#L114-L321)）

`extract_preferences(messages, config, max_messages=30)` 只扫描最近 30 条消息窗口：
1. **四维稳定偏好词典匹配（`_pick`）**：覆盖 `preferred_chart_type`（14 关键词）、`preferred_output`（5 关键词）、`preferred_currency`（CNY/USD）、`preferred_language`（zh/en）。
   - **长键优先**：关键词按长度降序匹配，保证 `"饼状图"` 先于 `"饼图"` 命中，避免子串误判。
   - **语境门禁**：必须同时包含显式触发词 `PREFERENCE_TRIGGERS`（`"以后"`、`"默认"`、`"记住"` 等）或祈使提示词 `IMPERATIVE_HINTS`（`"用"`、`"输出"`、`"画"` 等）。
   - **否定句过滤与改口取尾**：按中英文标点及 `"改成"`/`"改为"`/`"换成"` 切分子句；命中 `不要|别用|不用|这次|本次|临时...` 的否定或临时子句直接跳过，最后保留**最后一个肯定子句**的取值（例如“别用柱状图了，以后都换成折线图”能精准抽到 `line` 而非 `bar`）。
2. **近期上下文捕捉**：倒序提取最多 `max_recent_queries`（5）条去重用户原话（截断 60 字符）；优先从 AI `tool_calls` 参数（含 `supplier` / `part` 字段）收集实体 `_collect_tool_entities`，仅当工具调用未命中供应商时才启用正则 `_extract_supplier_names` 兜底并剥离 `"这两家"` 等尾部指示噪声词。
3. **情节摘要压缩（`summarize_episode`）**：提取首条用户消息作 `goal`（限 200 字）、最后一条非空 AI 回复作 `outcome`（限 `episode_summary_chars=400` 字）、去重工具调用序列，并按 `TASK_TYPE_KEYWORDS` 归类为 `analysis / order / inventory / supplier / general`。

### 3. 双时态冲突消解与单向合并（[`keeper.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/keeper.py#L158-L386)）

- **`merge_preferences(updates, source)`**：
  1. 先调用 `load_preferences()` 读出既有字典；
  2. 对每个更新字段执行 `_merge_value()`：列表类型（`recent_suppliers` 上限 10、`recent_queries` 上限 5）执行“新值在前 + 去重 + 截断”，标量类型直接覆盖，绝不抹除本次未提及的旧字段；
  3. 写回 `("user-preferences", user_id)` 投影后，遍历 `STABLE_PREFERENCE_KEYS`（图表、输出格式、币种、语言）调用 `upsert_semantic()` 写入真正的语义记忆。
- **`upsert_semantic(key, content, ...)`**：
  1. 调用 `active_semantic(key)` 找出同 `key` 下有效且最新的现役条目；
  2. **同值确认**：若 `current.content == content`，不生成新版本，只调 `current.touch()`（`access_count += 1`）并刷新 `last_accessed_at`；
  3. **偏好改口**：若值发生变化，构造新 `MemoryItem(id=new_id("sem"))`，对旧条目调用 `current.invalidate(by=replacement.id)` 写入 `invalidated_at` 与 `supersedes`，分别落库。旧记录自动被 `tier()` 划入 `COLD`，新记录接管 `WARM`。

### 4. COLD 层检索打分公式（[`scoring.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/scoring.py#L23-L153)）

1. **中英混合分词 `tokenize(text)`**：文本转小写后，英文/数字按单词切分，连续中文同时切出**单字**与相邻**二元组（bigram）**，兼顾召回率与词序区分度。
2. **标准 BM25 与零命中硬熔断**：
   - 使用参数 `k1 = 1.5, b = 0.75` 计算每条候选记忆的原始 BM25 分 `raw_score`；
   - **关键硬约束**：在 [`rank()`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/scoring.py#L137-L138) 中，若 `raw_score <= 0`（一个查询词都没命中）直接丢弃，防止时间衰减和置信度等“先验分”把毫不相关的记忆强行托过 `min_retrieval_score = 0.08` 阈值。
   - 对命中候选以 `max(raw)` 做最大最小值归一化得到 `text_score ∈ [0, 1]`。
3. **四维加权融合打分**：
   $$\text{Score} = 0.6 \times \text{text\_score} + 0.2 \times 0.5^{\frac{\text{age\_days}}{30.0}} + 0.1 \times \min\left(1.0, \frac{\text{access\_count}}{10}\right) + 0.1 \times \text{confidence}$$
   - 默认参数来自 [`MemoryConfig`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/config.py#L35-L65)：半衰期 `half_life_days = 30.0`、引用饱和上限 `cap = 10`、最低阈值 `min_retrieval_score = 0.08`、返回条数 `retrieval_k = 5`。
   - 召回后若 `touch=True`（默认开启），会对所有命中条目执行 `item.touch()` 并写回，形成“越常被回忆的记忆权重越稳固”的正反馈。

### 5. 遗忘淘汰与节流治理（[`keeper.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/keeper.py#L469-L517)）

`forget(force=False, now=None)` 执行三步容量与生命周期治理，返回 `{"expired": N, "history": N, "overflow": N}`：
1. **模块级时间窗节流**：比对全局字典 `_LAST_SWEEP[self.user_id]`，未满 `sweep_interval_seconds`（默认 900 秒 = 15 分钟）直接跳过，避免每轮对话结束全表扫描 3 个命名空间。
2. **TTL 过期清理**：扫描 `SEMANTIC` / `EPISODIC` / `PROCEDURAL`，删除所有 `is_expired(now)` 为真的条目（默认仅 `EPISODIC` 设 `episode_ttl_days = 90`）。
3. **同 key 语义历史版本修剪**：按 `item.key` 分组；若超过 `max_semantic_history`（默认 3），**强制先将未失效的 `active` 条目全部保留**，仅在 `stale_items`（`invalidated_at` 非空）中按 `(created_at, updated_at)` 降序保留剩余名额 `max(0, max_semantic_history - len(active))`，淘汰更早的失效旧值。
4. **情节容量截断**：若某用户情节数超过 `max_episodes`（默认 200），按 `(created_at, updated_at)` 降序保留最新 200 条，删除溢出旧情节。

---

## 四、全景流程图与场景时序图

### 1. 三层记忆生命周期与读写数据流全景

```mermaid
flowchart TD
    UserReq["用户提问 / SSE 会话请求"] --> WarmMW["WarmMemoryMiddleware.awrap_model_call"]
    WarmMW --> KeeperRead["MemoryKeeper.build_warm_brief()"]
    KeeperRead --> CheckValid{"记忆有效且未过期?"}
    CheckValid -->|"有效 semantic / 7天内 episodic"| WarmLayer["WARM 层注入 LIVE_USER_MEMORY 槽位"]
    CheckValid -->|"超7天 episodic / procedural / 已失效 semantic"| ColdLayer["COLD 层留档 (不进提示词)"]

    WarmLayer --> AgentRun["Agent 推理循环 (HOT 层由 Checkpointer 托管)"]
    AgentRun -->|"询问上次/历史订单"| ReadMemTool["工具: read_memory() -> scoring.rank()"]
    ReadMemTool --> ColdLayer
    AgentRun -->|"用户说: 记住/以后都..."| RememberTool["工具: remember() -> upsert_semantic / procedural"]

    AgentRun -->|"单轮对话结束 after_agent"| UpdateMW["MemoryUpdateMiddleware"]
    AgentRun -->|"单轮对话结束 after_agent"| ConsolMW["MemoryConsolidationMiddleware"]

    UpdateMW --> ExtractPref["extractor.extract_preferences()"]
    ExtractPref --> MergePref["MemoryKeeper.merge_preferences()"]
    MergePref --> ResolveConflict["upsert_semantic() 双时态标旧 + 单向更新投影"]

    ConsolMW --> SumEp["extractor.summarize_episode()"]
    SumEp --> ArchiveEp["MemoryKeeper.archive_episode() (ep_thread_id 幂等)"]
    ArchiveEp --> ForgetSweep["MemoryKeeper.forget() (_LAST_SWEEP 900s 节流)"]
    RememberTool --> KeeperStore["LangGraph Store (PostgresKVStore)"]
    ResolveConflict --> KeeperStore
    ForgetSweep --> KeeperStore
```

### 2. 场景 1：语义偏好“改口”的双时态冲突消解与 WARM 实时刷新

> **案例**：用户第 1 轮曾偏好 `bar`（柱状图），第 2 轮改口说“不要再用柱状图了，以后都换成饼图”。系统不删除旧偏好，而是打标沉入 COLD，并在下一轮模型调用前刷新 WARM 槽位。

```mermaid
sequenceDiagram
autonumber
actor Buyer as 采购用户
participant AgentFlow as LangGraph主图
participant UpdateMW as MemoryUpdateMiddleware
participant Extractor as extractor规则抽取器
participant Keeper as MemoryKeeper
participant KVStore as Store存储(PostgresKVStore)
participant WarmMW as WarmMemoryMiddleware

Note over Buyer,KVStore: 【第 N 轮结束】偏好改口提取与双时态冲突消解
Buyer->>AgentFlow: "不要再用柱状图了，以后都换成饼图"
AgentFlow->>UpdateMW: 触发 after_agent(state, runtime)
UpdateMW->>UpdateMW: 切片取最后一条 human 消息起的本轮片段
UpdateMW->>Extractor: extract_preferences(current_messages)
Extractor->>Extractor: _pick() 跳过"不要再用柱状图"否定子句<br/>命中肯定子句"换成饼图" -> preferred_chart_type="pie"
Extractor-->>UpdateMW: 返回 updates={"preferred_chart_type": "pie", ...}
UpdateMW->>Keeper: merge_preferences(updates, source={"thread_id": tid})
Keeper->>KVStore: get(("user-preferences", uid), "preferences")
KVStore-->>Keeper: 返回旧投影 {"preferred_chart_type": "bar", "preferred_currency": "CNY"}
Keeper->>KVStore: put(投影, {"preferred_chart_type": "pie", "preferred_currency": "CNY"})
Keeper->>Keeper: upsert_semantic("preferred_chart_type", "pie")
Keeper->>KVStore: search(("memories", uid, "semantic")) 找现役条目
KVStore-->>Keeper: 返回旧条目 sem_aaa (content="bar")
Keeper->>Keeper: sem_aaa.invalidate(by="sem_bbb")<br/>构造新条目 sem_bbb (content="pie")
Keeper->>KVStore: put(sem_aaa [已标 invalidated_at]) & put(sem_bbb [现役])

Note over Buyer,WarmMW: 【第 N+1 轮开始】模型调用前自动刷新 WARM 摘要
Buyer->>AgentFlow: 发起新一轮提问"画个供应商金额占比图"
AgentFlow->>WarmMW: awrap_model_call(request, handler)
WarmMW->>Keeper: build_warm_brief()
Keeper->>KVStore: list_items("semantic") + recent_episodes(7天)
KVStore-->>Keeper: 返回 sem_aaa(invalidated) 与 sem_bbb(valid)
Keeper->>Keeper: 过滤失效 sem_aaa，仅拼接有效 sem_bbb 与近7天情节
Keeper-->>WarmMW: 返回 "- 图表类型偏好：pie\n- 近期任务：..."
WarmMW->>WarmMW: 替换 SystemMessage 中的 <!-- LIVE_USER_MEMORY -->
WarmMW->>AgentFlow: handler(refreshed_request) 携带最新偏好推理
```

### 3. 场景 2：COLD 层 BM25+ 按需检索与遗忘扫描节流

> **案例**：用户跨会话追问“之前查过的绿的谐波减速机报价是多少？”，模型通过 `read_memory` 唤醒 COLD 层；而在每轮对话结束时，`MemoryConsolidationMiddleware` 负责归档情节并受 `_LAST_SWEEP` 节流保护执行清理。

```mermaid
sequenceDiagram
autonumber
actor Buyer as 采购用户
participant MainLLM as 主Agent模型
participant MemTool as read_memory工具
participant Keeper as MemoryKeeper
participant Scorer as scoring打分器
participant KVStore as Store存储
participant ConsolMW as MemoryConsolidationMiddleware

Note over Buyer,KVStore: 【跨会话检索 COLD 层】
Buyer->>MainLLM: "之前查过的绿的谐波减速机报价是多少？"
MainLLM->>MemTool: 调用 read_memory(query="绿的谐波 减速机 报价", limit=5)
MemTool->>MemTool: 从 ContextVar 读取当前 store 与 user_id
MemTool->>Keeper: search_text("绿的谐波 减速机 报价", k=5)
Keeper->>KVStore: all_items() 拉取 semantic/episodic/procedural
KVStore-->>Keeper: 返回候选集，过滤出 is_valid()==True 项
Keeper->>Scorer: rank(query, candidates, config)
Scorer->>Scorer: tokenize() 中英混合分词 + bigram<br/>计算 BM25 raw_score
alt raw_score <= 0 (零词命中)
    Scorer->>Scorer: 直接丢弃，防止时间/置信度先验分抬过阈值
else raw_score > 0
    Scorer->>Scorer: 归一化 text_score<br/>计算 0.6*text + 0.2*recency + 0.1*access + 0.1*conf
end
Scorer-->>Keeper: 按总分降序返回命中列表
Keeper->>Keeper: 过滤 score >= 0.08，对命中条目执行 item.touch()
Keeper->>KVStore: put(updated_item) 持久化 access_count+1
Keeper-->>MemTool: 格式化返回 "[episodic/2026-11-10/相关度 0.84] ..."
MemTool-->>MainLLM: 带着历史证据生成最终回复

Note over MainLLM,ConsolMW: 【本轮收尾归档与节流遗忘】
MainLLM->>ConsolMW: after_agent(state, runtime)
ConsolMW->>Keeper: archive_episode(thread_id, ...) -> put(id="ep_"+thread_id)
ConsolMW->>Keeper: forget(force=False)
alt 距上次扫描 < 900s (_LAST_SWEEP[uid])
    Keeper-->>ConsolMW: 直接跳过扫描，返回 {0, 0, 0}
else 距上次扫描 >= 900s
    Keeper->>KVStore: 清理过期 TTL + 超限失效语义历史(保留 active) + 超 200 情节
    Keeper-->>ConsolMW: 返回实际清理统计 stats
end
```

---

## 五、防坑指南（源码级 Pitfalls & 已踩雷区）

1. **节流状态绝不能放在 `MemoryKeeper` 实例属性上**
   - 详见 [`keeper.py#L67-L71`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/keeper.py#L67-L71)：`WarmMemoryMiddleware`、`MemoryUpdateMiddleware`、`MemoryConsolidationMiddleware` 与 `read_memory` 每次请求都会现场 `new MemoryKeeper(...)`。如果把 `_last_sweep` 放到 `self` 上，每次实例化都会归零，导致每轮对话结束都全量扫描三个命名空间。源码已将其收敛为模块级共享字典 `_LAST_SWEEP[user_id]`。
2. **遗忘清理同 key 语义历史时，绝对禁止把现役条目的名字塞进淘汰队列**
   - 详见 [`keeper.py#L491-L508`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/keeper.py#L491-L508) 与 [`types.py#L30-L33`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/types.py#L30-L33)：当短时间内多次写入同一个 `key` 时，如果时间戳精度为秒，排序可能出现并列进而误删现役新值。源码通过双保险防御：**时间戳精确到微秒 (`timespec="microseconds"`)** + **淘汰前将 `active` 与 `stale_items` 物理拆分，只允许切片删除 `stale_items`**。
3. **老用户偏好迁移不可“一叶障目”跳过**
   - 详见 [`keeper.py#L563-L584`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/keeper.py#L563-L584)：早期逻辑若直接判断 `if self.list_items(SEMANTIC): return 0`，只要用户先通过 `remember` 写入过任意自定义语义记忆，存量 `("user-preferences", user_id)` 里的图表/格式偏好就永远迁移不过来。现在改成按 `STABLE_PREFERENCE_KEYS` 集合逐 `key` 判定是否存在。
4. **`run_config.py` 读取 `thread_id` 的 LangGraph 陷阱**
   - 详见 [`run_config.py#L1-L11`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/run_config.py#L1-L11)：LangGraph 中间件回调传入的 `runtime` 对象本身**没有 `config` 属性**！若直接写 `runtime.config` 会永远拿不到 `thread_id`，导致 `MemoryConsolidationMiddleware` 因 `thread_id` 为空而跳过归档（源码故意跳过空 `thread_id` 以免覆盖写死成 `ep_unknown`）。必须先调 `langgraph.config.get_config()`，仅在非图上下文抛 `RuntimeError` 时降级读 `getattr(runtime, "config", {})`。
5. **`prompts.py` 中 `MEMORY_USAGE_PROMPT` 的花括号拼接顺序**
   - 详见 [`prompts.py#L93-L108`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/prompts.py#L93-L108) 与 [`main_agent.py#L387-L394`](file:///home/yang/ERP-AGENT-open-source/src/agent/main_agent.py#L387-L394)：`MAIN_SYSTEM_PROMPT` 需要先做 `.format(...)`，而 `MEMORY_USAGE_PROMPT` 是条件追加片段且可能含示例花括号，必须放在 `.format()` **之后**拼接。
6. **文档注释与底层存储演进的差异核实**
   - [`config.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/config.py#L4) 和 [`__init__.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory/__init__.py#L9) 的注释仍提及“单机 + MongoDB / pymongo”，这是因为该项目在 P7 阶段完成了存储层收敛（参见 [`ITERATION_LOG_v3.md`](file:///home/yang/ERP-AGENT-open-source/docs/ITERATION_LOG_v3.md#L58-L65)），将底层持久化从 MongoDB 整体迁移至 [`PostgresKVStore`](file:///home/yang/ERP-AGENT-open-source/src/api_view/postgres_store.py)。由于 `MemoryKeeper` 仅依赖 `get/put/search/delete` 接口，内存模块代码本身无需一行改动即可无缝切换。

---

## 六、高频八股与面试怎么答

### 1. 为什么在智能体项目里设计 HOT / WARM / COLD 三层记忆，而不是全部放进 `system_prompt` 或全量 RAG？
> “我们按照**访问频率、Token 成本和确定性**把记忆分成三层：
> 1. **HOT 层**交给 LangGraph Checkpointer（`AsyncPostgresSaver`），存当前会话完整对话上下文；
> 2. **WARM 层**只放**有效语义偏好**和**7 天内最多 5 条高信号情节摘要**，由 `WarmMemoryMiddleware` 在每轮模型调用前刷新注入到 `<!-- LIVE_USER_MEMORY -->` 占位符（上限 4000 字符），解决‘跨会话失忆’又不撑爆窗口；
> 3. **COLD 层**存超期情节、已被取代的历史偏好以及 `procedural` 程序记忆，平时零 Token 占用，只有用户提到‘上次/之前’时通过 `read_memory` 按需检索打捞。这种冷热分离比每轮无脑 RAG 省延迟，也比全量塞提示词更省钱且不稀释注意力。”

### 2. 用户在多轮对话中偏好“改口”（比如从柱状图改成饼图），你们如何实现更新与历史可追溯？
> “我们采用**双时态（Bitemporal）模型 + 逻辑键与物理键分离**的方案：
> - `MemoryItem` 中用 `key`（如 `preferred_chart_type`）表示逻辑冲突键，而 Store 物理存储键 `store_key` 恒为唯一的 `sem_<hex>`；
> - 当用户改口时，`MemoryKeeper.upsert_semantic()` 不会直接覆盖旧记录，而是给旧记录标上 `invalidated_at` 和 `supersedes=<新ID>`，让旧记录自然被 `tier()` 划入 COLD 层存档，同时写入新记录作为 WARM 层唯一现役版本；
> - 到了 `forget()` 周期淘汰时，只有当同 `key` 版本数超过 `max_semantic_history=3` 才清理**已失效的旧版本**，现役有效版本在代码上受硬保护绝不误删。”

### 3. 你们的 COLD 层检索为什么没上向量数据库？BM25 怎么避免“完全不相关的旧记忆靠新鲜度分混进结果”？
> “在这个采购助手场景中，单用户的 COLD 记忆规模在几百条量级（`max_episodes=200`）。在这个量级下，纯 Python 标准库实现的**中英混合分词（英文按词、中文按单字 + bigram）+ BM25**不仅零外部依赖、无 Embedding 网络抖动，还完全可解释。
>
> 综合打分采用 `0.6*text_score + 0.2*recency(30天半衰期) + 0.1*access(上限10次) + 0.1*confidence`。这里有一个非常关键的细节：**在 `scoring.rank()` 里，只要 `BM25 raw_score <= 0`（查询词一个都没命中），必须立刻过滤淘汰**。如果不做这层硬截断，一条毫无关系但刚创建的记忆会凭 `0.2*1.0 + 0.1*0.8 = 0.28` 的先验分轻松越过 `min_retrieval_score=0.08` 阈值，直接污染大模型上下文。”

### 4. 如何解决记忆写入并发覆盖与中间件频繁扫库的性能问题？
> “第一，收敛**单一写入口（Single Writer）**：无论是自动偏好抽取中间件 `MemoryUpdateMiddleware`、归档中间件 `MemoryConsolidationMiddleware`，还是模型显式调用的 `remember` 工具，统一只能走 `MemoryKeeper` 门面，由 `merge_preferences()` 执行先读、列表并集限长合并、再整体写回并同步语义记忆，彻底消除了早期的整键覆盖丢字段 Bug。
>
> 第二，遗忘扫描做了**模块级按 `user_id` 节流（`_LAST_SWEEP`，默认 900 秒）**。因为中间件每轮都会重新实例化 `MemoryKeeper`，如果节流时间戳放在实例里就会彻底失效；放到模块级共享映射后，一个用户 15 分钟内最多触发一次全命名空间淘汰扫描。”
