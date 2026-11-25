# ERP 智能采购助手（ERP-AGENT-open-source）迭代日志 v3 — P6 安全、鉴权与高并发防护加固

> **迭代周期**: 2026-11-21  
> **目标**: 彻底消除 FastAPI Web 层裸奔、跨用户越权、HITL 自批漏洞、单机无界内存、沙箱静默回退 `LocalShell`、文档滞后与 Go DTM 并发竞态等短板。

---

## 一、P6 改造清单

| 编号 | 模块 / 文件 | 原有问题 | 本轮生产化改造 |
| :--- | :--- | :--- | :--- |
| **P6-1** | [src/api_view/auth.py](../src/api_view/auth.py) | FastAPI 无身份鉴权 | 新增零新增外部依赖的 HS256 JWT 鉴权、`UserIdentity(buyer/approver/admin)`、`WEB_AUTH_SECRET` 缺失时 **Fail-Closed (503)**；实现 HITL 审批职责分离 `assert_resume_permission` 与归属校验 `assert_thread_access` |
| **P6-2** | [src/api_view/api/chat.py](../src/api_view/api/chat.py)、[history.py](../src/api_view/api/history.py) | 信任前端明文 `user_id`，允许跨用户读写与自批订单 | `/api/chat/stream` 彻底忽略请求体伪造 `user_id`；`/resume` 强制仅 `approver`/`admin` 可执行 `approve`（普通 `buyer` 自批返回 `403`）；`/history`、`/state`、`/messages`、`DELETE` 全量校验会话归属 |
| **P6-3** | [src/api_view/web_main.py](../src/api_view/web_main.py)、[frontend/src/lib/api.ts](../frontend/src/lib/api.ts) | `allow_origins=["*"]` 搭配 `allow_credentials=True`、`/api/download` 缺路径穿越防护、缺探针/指标 | 收紧 CORS 为 `WEB_CORS_ORIGINS` 白名单；`/api/download/{filename}` 强制鉴权 + `resolve().is_relative_to()` 阻断目录穿越与符号链接逃逸；暴露 `/healthz`、`/readyz`、`/metrics`、`/api/auth/me`；前端 `api.ts` 自动附加 `Authorization: Bearer` |
| **P6-4** | [src/api_view/rate_limit.py](../src/api_view/rate_limit.py) | FastAPI 对话入口无限流与全局并发保护 | 新增 `WebRateLimiter`（有界 LRU 租户令牌桶默认 `rate=0.35/s, burst=8, max_buckets=10000` + 全局流式并发 `max_inflight=32`），超频 `429`、满载 `503`，`StreamingResponse` 异常安全归还槽位，导出 `erp_web_*` Prometheus 指标 |
| **P6-5** | [src/api_view/agent_loader.py](../src/api_view/agent_loader.py) | `self._sessions` 无限增长导致内存泄漏 | 改为 `OrderedDict` 有界 LRU（默认 `MAX_AGENT_SESSIONS=64`），淘汰时跳过 `run_lock.locked()` 的在途会话 |
| **P6-6** | [src/agent/main_agent.py](../src/agent/main_agent.py)、[sandbox_setup.py](../src/agent/backends/sandbox_setup.py) | Docker 异常时静默降级宿主机 `LocalShell` 或无限制基础容器 | 默认 **Fail-Closed** 抛出 `RuntimeError` 拒绝不安全回退（仅显式设置 `ALLOW_UNSAFE_LOCAL_SHELL=true` / `ALLOW_UNSAFE_BASIC_SANDBOX=true` 才允许调试降级） |
| **P6-7** | [erp-go/internal/erp/barrier.go](../erp-go/internal/erp/barrier.go)、[erp-go/README.md](../erp-go/README.md) | 并发下 `Call()` 每次调用 `dtmcli.SetCurrentDBType` 触发 `DATA RACE`；README 仍写旧版 SQLite | 将 `dtmcli.SetCurrentDBType(dtmcli.DBTypePostgres)` 移入 `init()` 一次性初始化消除竞态；同步更新 `erp-go/README.md` 至 PG + `dtmcli` + 鉴权 + 限流现状 |

---

## 二、本次实跑测试与真实基准指标（2026-11-21 实测）

### 1. Python 自动化测试与回归
- **Pytest 套件**（`src/test/test_p6_security_and_limits.py` 等 10 个测试文件）：
  - 命令：`.venv/bin/python -m pytest -q src/test/test_p6_security_and_limits.py src/test/test_p5_fixes.py src/test/test_sandbox_lifecycle.py src/test/test_observability.py src/test/test_progressive_skills.py src/test/test_chat_interrupts.py src/test/test_stock_idempotency.py src/test/test_hybrid_review.py src/test/test_jev_router.py src/test/test_memory_integration.py`
  - 结果：**`94 passed, 13 warnings, 17 subtests passed in 2.84s`**
- **三层记忆独立回归**：
  - 命令：`.venv/bin/python -m src.test.test_memory_layer`
  - 结果：**`34/34 passed`**

### 2. Go 后端并发竞态测试（含真实 PostgreSQL `127.0.0.1:15432/erp`）
- 命令：`cd /home/yang/ERP-AGENT-open-source/erp-go && go test -race -count=1 -v ./...`
- 结果：
  - `erp-go/internal/erp`：**PASS (`2.193s`)**
  - `erp-go/internal/httpapi`：**PASS (`3.295s`)** — 消除 `barrier.go` 数据竞争，4 协程并发 `POST /api/orders/create` 验证 `dtmcli` 屏障防重与 `expirable.LRU` 限流全部通过。

### 3. 前端 TypeScript 类型检查
- 命令：`cd /home/yang/ERP-AGENT-open-source/frontend && ./node_modules/.bin/tsc --noEmit`
- 结果：**exit code 0（无错误）**

### 4. P6 网关安全与并发基准实测（`evals/run_p6_benchmark.py`）
- 命令：`.venv/bin/python evals/run_p6_benchmark.py`（ASGITransport 直压真实 FastAPI 应用，`agent_loader` 使用测试替身）
- **实测数据**：
  1. **HS256 JWT 鉴权性能（1,000 次 `/api/auth/me`）**：
     - 成功：`1000 / 1000` (`200`)，总耗时 **`0.7202s`**，吞吐 **`1388.48 req/s`**
     - 延迟：**P50 = `0.559 ms`**，**P95 = `1.095 ms`**，**P99 = `2.385 ms`**
  2. **50 并发混合安全与限流压测（`max_inflight=64`）**：
     - 状态分布：**`200: 36`**（24 条合法并发流 + 8 条 burst 内 + 4 条主管审批）、**`401: 6`**（无令牌全拦截）、**`403: 4`**（采购员自批全拦截）、**`429: 4`**（单租户超出 burst=8 精准限流）
     - 总耗时 **`0.076s`**，**P50 = `68.734 ms`**，**P95 = `72.634 ms`**，结束后 `inflight_after = 0`（**零并发槽位泄漏**）
  3. **32 并发饱和过载保护（`max_inflight=16`）**：
     - 状态分布：**`200: 16`**、**`503: 16`**（精准稳态截断），**P50 = `53.445 ms`**，**P95 = `55.992 ms`**，结束后 `inflight_after = 0`（**零槽位泄漏**）
  4. **`AgentLoader` 有界 LRU 内存防护（100 模拟用户，`max_sessions=32`）**：
     - 最终驻留会话数：**`32`**，LRU 淘汰数：**`68`**（内存严格有界）

---

## 三、P7 存储收敛改造：MongoDB 全部迁移至 PostgreSQL（2026-11-21）

| 编号 | 模块 / 文件 | 改动内容 |
| :--- | :--- | :--- |
| **P7-1** | [requirements.txt](../requirements.txt)、[src/agent/config.py](../src/agent/config.py)、[src/api_view/web_config.py](../src/api_view/web_config.py) | 移除 `langgraph-checkpoint-mongodb` / `motor` / `pymongo`，引入 `langgraph-checkpoint-postgres`、`psycopg[binary]`、`psycopg-pool`；统一通过 `POSTGRES_DSN`（默认 `127.0.0.1:15432/erp`）管理同步/异步双连接池并幂等建表（`agent_kv_store`、`agent_conversations`、`agent_display_messages`、`agent_harness_traces`、`agent_sandbox_cache`） |
| **P7-2** | [src/api_view/postgres_store.py](../src/api_view/postgres_store.py)、[src/api_view/mongodb_store.py](../src/api_view/mongodb_store.py) | 新建 `PostgresKVStore(BaseStore)`，使用 `TEXT[]` + `JSONB` 与 `namespace[1:%s] = %s::text[]` 精确数组前缀隔离；原 `mongodb_store.py` 改为无 MongoDB 依赖的薄兼容别名 |
| **P7-3** | [src/api_view/agent_loader.py](../src/api_view/agent_loader.py)、[src/agent/backends/sandbox_manager.py](../src/agent/backends/sandbox_manager.py)、[src/api_view/web_main.py](../src/api_view/web_main.py) | `AgentLoader` 改为初始化 `AsyncPostgresSaver`（支撑 `astream`/`aget_state`）与 `PostgresKVStore`，会话/消息/Trace 全量写 PG；`SandboxManager` 缓存映射迁至 `agent_sandbox_cache`；`lifespan` 优雅关闭连接池 |
| **P7-4** | [src/test/test_p7_postgres_persistence.py](../src/test/test_p7_postgres_persistence.py)、[src/test/test_sandbox_lifecycle.py](../src/test/test_sandbox_lifecycle.py) | 新增直连真实 PostgreSQL (`127.0.0.1:15432/erp`) 的集成测试，覆盖 `PostgresKVStore` 前缀隔离/JSONB 过滤、`AsyncPostgresSaver` 跨实例 `interrupt()` + `Command(resume=...)` 恢复、`AgentLoader` CRUD 与清理 |

### P7 实测验证结果（2026-11-21）
- **Python 全量 pytest（含 P7 真实 PG 持久化 + P6 安全限流 + 原有回归）**：
  - `.venv/bin/python -m pytest -q src/test/test_p7_postgres_persistence.py src/test/test_p6_security_and_limits.py src/test/test_p5_fixes.py src/test/test_sandbox_lifecycle.py src/test/test_observability.py src/test/test_progressive_skills.py src/test/test_chat_interrupts.py src/test/test_stock_idempotency.py src/test/test_hybrid_review.py src/test/test_jev_router.py src/test/test_memory_integration.py`
  - **实测结果**：**`97 passed, 13 warnings, 17 subtests passed in 2.95s`**
- **三层记忆独立回归**：`.venv/bin/python -m src.test.test_memory_layer` → **`34/34 passed`**
- **Go 后端共库并发竞态测试**：`cd erp-go && go test -race -count=1 ./...` → **`erp-go/internal/erp` (`2.061s`) & `erp-go/internal/httpapi` (`3.032s`) 全部 PASS（0 Data Race）**
- **P7 后重跑网关并发基准**（`.venv/bin/python evals/run_p6_benchmark.py`）：
  - `mixed_rbac_rate_limit_50`：`0.0765s`，`200: 36, 401: 6, 403: 4, 429: 4`，`P50 = 68.328 ms`，`P95 = 72.581 ms`，`zero_slot_leak = true`
  - `concurrency_saturation_32`：`0.1203s`，`200: 16, 503: 16`，`P50 = 45.401 ms`，`P95 = 118.003 ms`，`zero_slot_leak = true`
  - `agent_loader_lru_100`：`resident_sessions = 32`，`evicted_sessions = 68`，`bounded_ok = true`

---

## 四、本次未测项（诚实声明）
- 前端 Next.js UI 浏览器手工点击回归、真实 Docker 容器镜像启动以及真实 DeepSeek API 在线对话流未在本轮重启重测（P6 基准与测试中的 `agent_loader`/LLM 流均使用离线替身，避免产生外部模型账单）。
