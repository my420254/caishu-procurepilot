# ERP-AGENT-open-source 模块级源码精读总索引

> **代码仓根目录**：[`ERP-AGENT-open-source`](file:///home/yang/ERP-AGENT-open-source)  
> **架构定位**：基于 **DeepAgent + LangGraph + FastMCP + Go (Gin/GORM/DTM)** 的试验台公开备件采购智能体系统。通过 **Harness Engineering** 四阶段工作流（`Planning → Executing → Review → Result`）、Fail-Closed 鉴权与容器隔离、以及三层记忆与渐进式技能披露，实现可控、可审计、幂等防重放的生产级 AI 采购闭环。

---

## 一、七大模块全景导航（01 ~ 07）

本系列文档采用**「一个模块一个文件夹」**组织，完整覆盖 `01_api_view` ~ `07_erp_go` 全部 **7 大模块（共 11 篇精读）**：从 Web 网关入口、Agent 编排核心、Docker 沙箱、15 层洋葱中间件、三层记忆引擎、MCP 23 接口到 Go + DTM 采购后端，均附有源码实证与 Typora 兼容 Mermaid 时序图。

| 模块文件夹 | 对应源码目录 | 核心职责 | 文档导航（第一部分 / 源码直达） |
| :--- | :--- | :--- | :--- |
| **`01_api_view`** | [`src/api_view/`](file:///home/yang/ERP-AGENT-open-source/src/api_view) | FastAPI 网关、HS256 JWT + SoD 职责分离、有界 LRU 令牌桶限流、三模式 SSE 流式引擎、用户级 `AgentLoader` 与 PostgreSQL 统一持久化 | • [01_web_main_auth_ratelimit.md](./01_api_view/01_web_main_auth_ratelimit.md)<br/>• [02_chat_history_and_loader.md](./01_api_view/02_chat_history_and_loader.md)<br/>• [03_postgres_persistence.md](./01_api_view/03_postgres_persistence.md) |
| **`02_agent_core`** | [`src/agent/`](file:///home/yang/ERP-AGENT-open-source/src/agent)<br/>[`src/agent/subagents/`](file:///home/yang/ERP-AGENT-open-source/src/agent/subagents) | `create_main_agent()` 7 步组装、三路 `CompositeBackend`、YAML 子 Agent 分层解析、Harness 阶段状态机、混合审查路由（DeepSeek/JEV）、Skills 三层渐进披露、Metadata-Only Langfuse 追踪 | • [01_main_agent_and_config.md](./02_agent_core/01_main_agent_and_config.md)<br/>• [02_harness_review_and_skills.md](./02_agent_core/02_harness_review_and_skills.md) |
| **`03_backends_sandbox`** | [`src/agent/backends/`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends) | Docker 7 层安全防护容器、五态生命周期（`WARM → CLAIMED → CACHED → CREATING → DESTROYED`）、`SandboxBackendProxy` 原子热替换与 `ContextVar` 请求级并发隔离 | • [01_sandbox_lifecycle_and_fail_closed.md](./03_backends_sandbox/01_sandbox_lifecycle_and_fail_closed.md) |
| **`04_middlewares`** | [`src/agent/middlewares/`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares) | 全量 10 个自定义中间件深度解析：出入库 `request_id` 幂等、沙箱自愈与 `pybreaker` 三态熔断、上下文/WARM 记忆注入、Skills 增量同步与用户技能恢复、偏好提取/情节归档、执行信号升级门禁与写后防重放审查 | • [01_middleware_stack.md](./04_middlewares/01_middleware_stack.md) |
| **`05_memory`** | [`src/agent/memory/`](file:///home/yang/ERP-AGENT-open-source/src/agent/memory) | HOT/WARM/COLD 三层记忆、`MemoryKeeper` 唯一写入口、规则/LLM 偏好抽取与冲突消解、BM25 + 时间衰减 + 引用频次混合检索与周期遗忘 | • [01_three_tier_memory_keeper.md](./05_memory/01_three_tier_memory_keeper.md) |
| **`06_tools_mcp`** | [`src/agent/tools/`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools)<br/>[`src/mcp_server/`](file:///home/yang/ERP-AGENT-open-source/src/mcp_server)<br/>[`frontend/`](file:///home/yang/ERP-AGENT-open-source/frontend) | Agent 工具集（MCP SSE 客户端、26 种图表、多格式文档、HITL 补单、联网检索与 Skill 安装）、FastMCP 网关（`:9000`，23 个 ERP 工具） | • [01_agent_tools_and_hitl.md](./06_tools_mcp/01_agent_tools_and_hitl.md)<br/>• [02_fastmcp_server_and_23_tools.md](./06_tools_mcp/02_fastmcp_server_and_23_tools.md) |
| **`07_erp_go`** | [`erp-go/`](file:///home/yang/ERP-AGENT-open-source/erp-go) | Go + Gin 采购服务（`:8081`）、`dtmcli` 分布式子事务屏障（`barriers` 表防重）、条件 SQL 防超卖、订单状态机 `0→1→2→3→4`、Redis 可选缓存（15s TTL）、IP 限流与写接口 Bearer 鉴权 | • [01_go_router_store_cache_barrier.md](./07_erp_go/01_go_router_store_cache_barrier.md) |

---

## 二、推荐阅读顺序

```text
[1] 01_api_view/01_web_main_auth_ratelimit.md     ── 先搞清请求怎么进门（JWT、SoD、限流、CORS、防路径穿越）
[2] 01_api_view/02_chat_history_and_loader.md     ── 再看流式对话如何调度（AgentLoader LRU、三模式 SSE、run_lock）
[3] 01_api_view/03_postgres_persistence.md        ── 看懂状态存在哪（PG 双连接池、5 张业务表 + AsyncPostgresSaver）
[4] 02_agent_core/01_main_agent_and_config.md     ── 拆解 DeepAgent 7 步组装、三路路由与 YAML 子 Agent
[5] 02_agent_core/02_harness_review_and_skills.md ── 吃透 Harness 状态机、混合审查路由、渐进 Skills 与 Langfuse
[6] 03_backends_sandbox/01_sandbox_lifecycle_and_fail_closed.md ── 深入 7 层 Docker 隔离、五态生命周期与 Proxy 热替换
[7] 04_middlewares/01_middleware_stack.md                   ── 串起 15 层中间件在正序/洋葱/逆序钩子中的精密协同
[8] 05_memory/01_three_tier_memory_keeper.md                ── HOT/WARM/COLD 三层记忆与 MemoryKeeper 冲突消解
[9] 06_tools_mcp/01_agent_tools_and_hitl.md                 ── HITL 补单、图表/文档工具与联网安全护栏
[10] 06_tools_mcp/02_fastmcp_server_and_23_tools.md         ── FastMCP SSE 协议网关与 23 个供应链接口映射
[11] 07_erp_go/01_go_router_store_cache_barrier.md          ── Go 后端 DTM 子事务屏障、防超卖条件 SQL 与缓存
```

---

## 三、端到端系统架构与组件边界

```mermaid
flowchart TB
    BrowserUI["Next.js 16 前端 (:3000)<br/>SSE 消费 + HITL 审批卡片"]

    subgraph Mod01 ["01_api_view — FastAPI Web 网关 (:8000)"]
        WebMain["web_main.py<br/>CORS白名单 / 探针 / 安全下载"]
        RateLimit["rate_limit.py<br/>有界LRU令牌桶 + 全局并发上限32"]
        AuthGuard["auth.py<br/>HS256 JWT + SoD 审批职责分离"]
        ChatRouter["api/chat.py & api/history.py<br/>messages / values / custom 三流协议"]
        Loader["agent_loader.py<br/>OrderedDict 有界LRU(64) + run_lock"]
        PgStoreLayer["web_config.py & postgres_store.py<br/>同步/异步双池 + PostgresKVStore"]
    end

    subgraph Mod02 ["02_agent_core — DeepAgent 核心编排"]
        AgentGraph["main_agent.py<br/>create_deep_agent + CompositeBackend"]
        HarnessMod["harness.py & review_policy.py & jev_router.py<br/>四阶段状态机 + DeepSeek/JEV 混合路由"]
        ProgSkills["progressive_skills.py<br/>目录/正文/资源三层渐进披露"]
        SubAgents["subagents/loader.py<br/>procurement-analyst / procurement-order"]
        LangfuseMod["observability.py<br/>Metadata-Only 零正文追踪"]
    end

    subgraph Mod04 ["04_middlewares — 10大自定义中间件 + 框架限流"]
        MwStack["健康自愈 / 熔断器 / 幂等ID / 上下文注入<br/>WARM注入 / 偏好抽取 / 情节归档<br/>Skills增量同步 / 用户Skills恢复 / 审查门禁"]
    end

    subgraph Mod03 ["03_backends_sandbox — Docker 隔离执行"]
        SandboxProxy["sandbox_proxy.py & sandbox_holder.py<br/>原子热替换 + ContextVar并发绑定"]
        SandboxMgr["sandbox_manager.py & sandbox_setup.py<br/>五态生命周期 + 7层安全防护"]
        DockerBox["Docker 容器 (custom_opensandbox.py)<br/>read-only + tmpfs + seccomp + cap-drop"]
    end

    subgraph Mod05 ["05_memory — 三层记忆 (第二部分)"]
        MemoryMod["HOT(Checkpoint) / WARM(4000字) / COLD(BM25+衰减)<br/>MemoryKeeper 统一治理"]
    end

    subgraph Mod06 ["06_tools_and_mcp — 工具与 MCP 网关 (第二部分)"]
        AgentTools["35+ 工具: 23 MCP + 10 自定义 + 2 记忆 + 3 技能读取"]
        McpServer["FastMCP Server (:9000)<br/>SSE 协议 + ERPHttpClient 连接池"]
    end

    subgraph Mod07 ["07_erp_go — Go 采购后端 (:8081) (第二部分)"]
        GoApi["Gin HTTP API<br/>Bearer写鉴权 + LRU限流"]
        GoBarrier["dtmcli 屏障(barriers) + 条件SQL防超卖"]
        RedisCache["Redis (:6379, 可选15s缓存)"]
    end

    PgDB[("PostgreSQL (:15432)<br/>Checkpoints + 5张Agent表 + ERP业务表 + barriers")]
    ExtServices["外部依赖: DeepSeek API / TypeSafe JEV / Langfuse"]

    BrowserUI -->|"HTTP POST / SSE + Bearer JWT"| WebMain
    WebMain --> RateLimit --> AuthGuard --> ChatRouter
    ChatRouter --> Loader
    Loader --> PgStoreLayer
    PgStoreLayer --> PgDB
    Loader --> AgentGraph
    AgentGraph --> MwStack
    AgentGraph --> HarnessMod
    AgentGraph --> ProgSkills
    AgentGraph --> SubAgents
    ChatRouter -.->|"traced_stream / MetadataCallback"| LangfuseMod
    LangfuseMod -.->|"仅元数据(无正文)"| ExtServices
    AgentGraph --> SandboxProxy --> SandboxMgr --> DockerBox
    SandboxMgr -->|"agent_sandbox_cache"| PgDB
    MwStack --> MemoryMod
    MemoryMod -->|"PostgresKVStore"| PgDB
    AgentGraph --> AgentTools -->|"SSE"| McpServer
    McpServer -->|"HTTP REST + Bearer + X-Trace-Id"| GoApi
    GoApi --> GoBarrier --> PgDB
    GoApi -.-> RedisCache
    HarnessMod -->|"主推理 / 路由 / Grader"| ExtServices
```

---

## 四、端到端全链路时序图（从采购发起到 HITL 审批闭环）

下面的时序图以**“采购员发起高风险下单请求 → 触发 `interrupt` → 审批主管通过 `/resume` 批准 → Go DTM 屏障落库 → 写后防重放审查”**为主线，串联全部 7 个模块：

```mermaid
sequenceDiagram
autonumber
actor Buyer as "采购员 (Next.js)"
actor Approver as "审批主管 (Approver)"
participant WebApi as "FastAPI网关 (01_api_view)"
participant Loader as "AgentLoader (01_api_view)"
participant Mw as "中间件栈 (04_middlewares)"
participant Core as "Agent核心/Harness (02_agent_core)"
participant Sandbox as "Docker沙箱 (03_backends_sandbox)"
participant McpGw as "FastMCP网关 (06_mcp_server)"
participant ErpGo as "Go采购服务 (07_erp_go)"
participant PgDB as "PostgreSQL数据库"

Note over Buyer,PgDB: 阶段一：采购员发起对话请求，网关鉴权、限流与会话准备
Buyer->>WebApi: POST /api/chat/stream (Bearer JWT, message)
WebApi->>WebApi: WebRateLimiter.acquire(user:id)<br/>检查全局并发<=32 与 租户令牌桶
WebApi->>WebApi: get_current_user() HS256 验签<br/>忽略请求体伪造 user_id
WebApi->>Loader: get_session(user_id)
Loader->>PgDB: 首次启动初始化 AsyncPostgresSaver + 5张表
Loader-->>WebApi: 返回 User 专属 AgentSession (带 run_lock)
WebApi->>Loader: save_conversation(thread_id, owner_user_id)
WebApi->>WebApi: acquire session.run_lock + acquire_lease(user_id)<br/>bind_sandbox + bind_runtime (ContextVar隔离)

Note over WebApi,Sandbox: 阶段二：前置钩子自愈、上下文与路由准备
WebApi->>Core: session.agent.astream(stream_mode=["messages","values","custom"])
Core->>Mw: before_agent 正序执行
Mw->>Sandbox: SandboxHealthMiddleware 探测容器 ping()
alt 容器异常
    Mw->>Sandbox: rebuild() + Proxy.replace_backend() + on_rebuild 回填项目与Skills
end
Mw->>Core: HarnessPhaseMiddleware.abefore_agent()<br/>ReviewPolicy 识别“下单”注入 order rubric + 置 phase=planning
Mw->>Sandbox: SkillsSyncMiddleware & UserSkillsRestoreMiddleware<br/>增量校验/同步 /skills 与 /skills/custom
Core->>Mw: wrap_model_call 刷新 WARM 记忆 (<=4000字) 与 LIVE_SKILL_CATALOG

Note over Core,PgDB: 阶段三：委派子Agent并触发 HITL 人工审批中断
Core->>Core: 主Agent调用 task 委派 procurement-order 子Agent
Core-->>WebApi: values 流产出 phase=executing
Core->>McpGw: 检索零件与供应商信息 (part_query / supplier_get)
McpGw->>ErpGo: GET /api/parts/query & /api/suppliers/get
ErpGo-->>McpGw: 返回零件与供应商数据
McpGw-->>Core: 返回工具结果
Core->>Core: 子Agent 调用 order_create 命中 interrupt_on 策略
Core->>PgDB: AsyncPostgresSaver 保存中断 Checkpoint
Core-->>WebApi: values 流携带 __interrupt__ (在 messages 处理之前拦截)
WebApi->>PgDB: 保存 display_messages 与 harness_trace
WebApi-->>Buyer: SSE event: interrupt (hitl_approval) + done(interrupted=true)

Note over Approver,PgDB: 阶段四：审批主管异人审批恢复 (SoD 职责分离)
Approver->>WebApi: POST /api/chat/{thread_id}/resume (decisions=[{type:"approve"}])
WebApi->>WebApi: assert_resume_permission()<br/>若为普通 buyer 尝试 approve 直接返回 403！
WebApi->>Core: astream(Command(resume=resume_data))
Core->>Mw: StockIdempotencyMiddleware (若为出入库则注入 tool_call_id)
Core->>McpGw: 执行已批准的 order_create
McpGw->>ErpGo: POST /api/orders/create (Bearer ERP_API_TOKEN)
ErpGo->>PgDB: dtmcli 屏障(barriers表) + 原子事务创建待审核订单(status=0)
ErpGo-->>McpGw: 返回订单创建成功
McpGw-->>Core: ToolMessage 返回订单详情

Note over Core,PgDB: 阶段五：after_agent 逆序执行门禁、单轮防重放审查与记忆归档
Core->>Mw: ReviewExecutionGate.after_agent() (先于 Grader 执行)<br/>检测 write_or_execution_attempt / delegated_task 信号
Mw->>Core: SafeRubricMiddleware.aafter_agent()<br/>命中 _review_write_attempted -> 使用 max_iterations=1 单轮审查防重放
Core->>Mw: HarnessPhaseMiddleware.after_agent()<br/>写入 review_result，置 phase=result
Mw->>PgDB: MemoryUpdateMiddleware (WARM偏好) & MemoryConsolidationMiddleware (COLD归档)
WebApi->>PgDB: 持久化最终 display_messages 与 harness_trace
WebApi-->>Approver: SSE token + review_result + phase(result) + done(interrupted=false)
```

---

## 五、端口、核心环境变量与存储拓扑速查

| 组件 / 服务 | 默认端口 / 地址 | 关键环境变量 | 职责与核心约束 |
| :--- | :--- | :--- | :--- |
| **Frontend (Next.js 16)** | `:3000` | `NEXT_PUBLIC_API_BASE`, `NEXT_PUBLIC_API_TOKEN` | 流式对话 UI、Phase Bar、TodoList、HITL 审批卡片；自动附带 `Authorization: Bearer` |
| **FastAPI Web API (`01_api_view`)** | `:8000` | `WEB_AUTH_REQUIRED`, `WEB_AUTH_SECRET`, `WEB_CORS_ORIGINS`, `WEB_TENANT_RATE_PER_SEC`, `WEB_TENANT_BURST`, `WEB_MAX_INFLIGHT`, `MAX_AGENT_SESSIONS` | 默认开启 JWT Fail-Closed（缺密钥 `readyz` 与接口返回 `503`）；限流桶上限 `10000`；并发槽位上限 `32`；LRU 会话上限 `64` |
| **Agent Core (`02` / `03` / `04`)** | 进程内嵌 | `DEEPSEEK_API_KEY`, `LLM_MODEL`, `REVIEW_ROUTER_PROVIDER`, `TYPESAFE_API_KEY`, `ERP_LANGFUSE_ENABLED`, `ALLOW_UNSAFE_LOCAL_SHELL`, `ALLOW_UNSAFE_BASIC_SANDBOX` | 主推与审查默认均关思考；沙箱默认 Fail-Closed；Langfuse 默认关闭且 Metadata-Only |
| **FastMCP 网关 (`06_mcp_server`)** | `:9000` (`/sse`) | `MCP_SERVER_URL`, `ERP_BASE_URL`, `ERP_API_TOKEN` | 暴露 23 个标准化采购工具，透传 `X-Trace-Id` / `traceparent` 到 Go 服务 |
| **Go 采购服务 (`07_erp_go`)** | `:8081` | `ERP_DSN`, `ERP_HTTP_ADDR`, `ERP_API_TOKEN`, `ERP_RATE_RPS`, `REDIS_ADDR` | 写接口强制 Bearer 鉴权；`dtmcli` 屏障幂等；`/healthz` / `/readyz` / `/metrics` |
| **PostgreSQL** | `127.0.0.1:15432/erp` | `POSTGRES_DSN`, `ERP_DSN` | 单库双域：LangGraph Checkpoint + 5 张 Agent 持久化表 + ERP 业务表与 `barriers` 表 |
| **Redis (可选)** | `127.0.0.1:6379` | `REDIS_ADDR` | 仅 Go 服务用于零件详情/库存预警 15s 读缓存；不可用时自动降级直读 PG |
