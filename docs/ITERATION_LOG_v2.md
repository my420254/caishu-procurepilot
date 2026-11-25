# ERP 智能采购助手（ERP-AGENT-open-source）迭代日志 v2 — 企业级生产化改造

> **迭代周期**: 2026-11-15  
> **覆盖范围**: P0 全量审计 → P3 可观测性联调 → P4 `erp-go` PostgreSQL 与 DTM 事务重构 → P5 Python Agent 沙箱安全与多物料 HITL 升级  

---

## 一、P0 审计发现与 P4/P5 改造映射

| 编号 | 模块 | 审计发现（P0） | 生产级改造（P4 / P5） | 状态 |
| --- | --- | --- | --- | --- |
| G1 | `erp-go/internal/httpapi/router.go` | 全量 `/api/*` 写接口零鉴权 | 新增 `requireAuthForWrites` Bearer Token 鉴权中间件，未授权写请求返回 `401` | ✅ 已完成 |
| G2 | `erp-go/internal/erp/store.go` | 默认 SQLite 单写锁，非企业级高并发存储 | 切换默认主库为 PostgreSQL（连接池 `MaxOpenConns=50`、`MaxIdleConns=10`、`ConnMaxLifetime=30m`），`uniq_barrier` 唯一约束 | ✅ 已完成 |
| G3 | `erp-go/internal/httpapi/router.go` | IP 限流 map 无淘汰策略导致内存泄漏 | 替换为有界带过期淘汰的 `github.com/hashicorp/golang-lru/v2/expirable` | ✅ 已完成 |
| G4 | `erp-go/cmd/server/main.go` | 无优雅退出，易截断在途事务 | 接入信号监听与优雅关闭流程，默认使用 PostgreSQL DSN | ✅ 已完成 |
| G5 | `erp-go/internal/httpapi/router.go` | 缺少 Prometheus 指标与结构化追踪 | 暴露 `/metrics`（`prometheus/client_golang`）、注入 `X-Request-ID` 与 `slog` 结构化日志 | ✅ 已完成 |
| G6 | `erp-go/internal/httpapi/router.go` | 缺少 Liveness / Readiness 分离探针 | 拆分 `/healthz`（存活）与 `/readyz`（就绪，含 `cache.Ping`） | ✅ 已完成 |
| G7 | `erp-go/internal/erp/barrier.go` | 自研简易 barrier 实现 | 接入标准 `github.com/dtm-labs/client/dtmcli`（`DBTypePostgres`、`bb.CallWithDB`）实现标准分布式子事务屏障与幂等去重 | ✅ 已完成 |
| P5-1 | `src/agent/backends/sandbox_setup.py` | 沙箱 `/workspace` 挂载 `noexec` 导致 C 扩展包无法执行 | 移除 `/workspace` 的 `noexec` 挂载限制，恢复正常二进制/扩展执行 | ✅ 已完成 |
| P5-2 | `src/agent/middlewares/sandbox_breaker.py` | `SANDBOX_TOOLS` 熔断器漏拦截图表/脚本/报告工具 | 补齐图表、脚本、报告等沙箱工具至 `SANDBOX_TOOLS` 熔断覆盖列表 | ✅ 已完成 |
| P5-3 | `src/agent/tools/hitl_tools.py` | 多物料 HITL 补充解析仅修改 `orderDetail[0]` | 修复 `parse_supplement_text` 支持多物料 `orderDetail` 逐项解析与更新 | ✅ 已完成 |
| P5-4 | `requirements.txt` & `.venv` | 缺失 `langfuse` 依赖导致单测报错 | 在 `requirements.txt` 补充 `langfuse>=2.50.0` 与 `prometheus-client>=0.21.0` 并完成 `.venv` 安装 | ✅ 已完成 |
| P5-5 | `src/skills/procurement/*/SKILL.md` | 采购 Skill 存在路由重叠与竞争 | 为 `web-scraper`、`web-content-fetcher`、`price-comparison`、`supplier-analysis` 增补 `when_to_use` 边界消歧说明 | ✅ 已完成 |

---

## 二、实测验收结果（2026-11-15）

### 1. `erp-go`（PostgreSQL + DTM 子事务屏障 + 鉴权/限流/探针/指标）
- **运行命令**: `cd /home/yang/ERP-AGENT-open-source/erp-go && go test -race ./...`
- **实测结果**:
  - `erp-go/internal/erp`: `ok` (`1.326s`) — 包含真实 PostgreSQL (`127.0.0.1:15432/erp`) 下的 `dtmcli` 幂等建单与重复请求屏障拦截
  - `erp-go/internal/httpapi`: `ok` (`2.001s`) — 包含 `TestEnterpriseAuthMetricsHealthAndPostgresBarrier`（验证写接口 Bearer 鉴权、`expirable.LRU` 限流、`/metrics`、`/healthz` & `/readyz`）

### 2. Python Agent & Skills（`ERP-AGENT-open-source/src`）
- **运行命令**: `cd /home/yang/ERP-AGENT-open-source && .venv/bin/python -m pytest -q src/test/test_p5_fixes.py src/test/test_sandbox_lifecycle.py src/test/test_observability.py src/test/test_progressive_skills.py src/test/test_chat_interrupts.py src/test/test_stock_idempotency.py`
- **实测结果**: `47 passed, 13 warnings, 13 subtests passed in 2.11s`

### 3. 可观测性联动（P3）
- `mojing-backend/deploy/observability/prometheus.yml` 已接入 `erp-go` 抓取目标。
- `mojing-backend/deploy/observability/alerts.yml` 已配置 `MojingOrErpHigh5xx` 等告警规则。
