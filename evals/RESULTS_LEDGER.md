# 采枢（CaiShu · ProcurePilot）全仓库测试与精度演进总台账（Evaluation Ledger）

> **唯一事实源**：本文件统一沉淀全仓库 **0 元确定性回归、离线检索/路由精度、以及真模型在线验尸数据**，确保每次改动与每次在线 Token 消耗都有精确基线与横向对比证据。

---

## 一、全版本横向演进总览

| 阶段 / 日期 | 核心架构变更 | Go 测试 (`erp-go`) | Pytest 自动化回归 | 记忆检索精度 (DEV / TEST) | 38 工具 & 9 技能 & 前端 | 真模型在线实测结果 (`deepseek-flash`) |
|---|---|---|---|---|---|---|
| **历史基线**<br/>`2026-10-11` / `10-23` | 初版业务闭环与混合审查路由评测 | — | 组件回归 `7/7`、记忆 `8/8` | — | — | **业务集**：`36/36`（12 场景模板×3 变体，[EXPANDED_REPORT.md](./business/results/EXPANDED_REPORT.md)）<br/>**审查路由**：DeepSeek `dev 97.50% / test 87.50%`；JEV `dev 95.00% / test 80.83%`（[paired-v1 REPORT.md](./review_routing/results/paired-v1/REPORT.md)） |
| **Phase 1: 生产级收敛**<br/>`2026-11-27` | 沙箱原生二进制 I/O、26/26 真图表 + CJK 字体、9/9 断网技能、防死循环 + 12/12 上限、`:8010` 启动预热（`1681.2ms`）、JWT 看图/下载、38/38 工具标准答案 | `go test ./...` 全绿 | `152 passed, 17 subtests` + `memory_layer 34/34` | **DEV `64/72 (88.9%)`**<br/>**TEST `21/24 (87.5%)`**<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>`tsc --noEmit` 0 错 | **6 道在线金题全过**：<br/>• `L-TTFT-01`: 预热后 **TTFT = `1,766.9 ms`**（总 `2,233.7 ms`）<br/>• `L-CHART-BIN-02`: PNG `>15KB` HTTP 200 无截断<br/>• `L-SOD-HITL-06`: `PO-LIVE-F61B96`（`status=1`, `buyer_zhang`）落库（[Phase 1 Report](../.scratch/caishu-production-hardening/final-acceptance-report.md)） |
| **Phase 2: 架构纯化**<br/>`2026-11-27` | 修复前端 `interrupt`/`/resume`/`/state`/去 `user-001` 契约、`install_skill` 租户隔离与危险代码硬拦截、`/api/download/` 租户隔离、清退 2 空壳中间件与 33 僵尸脚本、隔离宿主机 `:6379` Redis、落地 `pyproject.toml` 零忽略 pytest | `go test -race ./...` 全绿 | **零参数裸跑 `195 passed`** (`88.74s`) + **3 项变异反证 3/3 击杀** | **DEV `64/72 (88.9%)`**<br/>**TEST `21/24 (87.5%)`**<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>`npm run build` 0 错 | **真 UI 契约闭环全过**（2 轮 LLM）：<br/>• 无参 `/api/history` `200`、旧重复端点 `404`<br/>• `interrupt(tool_name="order_create")` → `GET /state` → `{"resume": ...}` 落库 `PO-CLEAN-937182`<br/>• 标题保持不被覆盖、`/api/download/` 跨租户 `404`（[Phase 2 Report](../.scratch/caishu-clean-architecture/final-acceptance-report.md)） |
| **Phase 3: 严格主从隔离**<br/>`2026-11-28` | RBAC × Task-Scoped 双层隔离（CaMeL 防间接提示词注入）：主 Agent 物理剥离 9 个专属工具、`warehouse` 自动裁剪空壳订单子代理、YAML 补全、子图 `interrupt` Checkpoint 与 `toolCalls` 落库根治 | `go test -race ./...` 全绿 | **零参数裸跑 `198 passed`** (`95.77s`) + **3 项变异反证 3/3 击杀** | **DEV `64/72 (88.9%)`**<br/>**TEST `21/24 (87.5%)`**<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>`npm run build` 0 错 | **双轨在线真链路全过**（2 轮 LLM）：<br/>• 快查链路：`["part_get"]`（零 `task` 委派）<br/>• 下单链路：`["task", "part_get", "order_get", "order_create"]` → `PO-SUB-45B78C` 落库且 `display_messages` 保留全量轨迹（[Phase 3 Report](../.scratch/caishu-strict-subagent-isolation/final-acceptance-report.md)） |
| **Phase 4: 三阶段 AgentOps 闭环与精度提纯**<br/>`2026-11-28` | 记忆 IDF 特异性覆盖度门禁 + 强型号区分、纯词义解释路由零误审、`golden_200.jsonl`（40/30/15/15）+ 三层漏斗 + CoT 二元 Judge ($\kappa=1.0$) + `release_gate.py`、SHA-256 粘性金丝雀 A/B + `ShadowWriteShield`、PG `agent_turn_telemetry` + 👍/👎 反馈 UI + 隐式重述/纠错检测、真库 Bad Case 挖掘脱敏 + 四维归因 + 写屏蔽沙箱重放回流 | `go test -race ./...` 全绿 | **零参数裸跑 `213 passed`** (`97.11s`) + **4 项变异反证 4/4 击杀** + `release_gate` PASSED | **DEV `67/72 (93.1%)`**（`negative_isolation 11/12 = 91.7%`）<br/>**TEST `24/24 (100.0%)`**（`negative_isolation 4/4 = 100.0%`）<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>`npm run build` 0 错（含 👍/👎 气泡 UI） | **AgentOps 闭环真链路全过**（2 轮 `deepseek-flash`）：<br/>• `canary_percent=100` → `ab_variant="canary_v2"`（`["part_get"]`, `2497ms`）<br/>• 纠错追问自动反标 `negative_cue_rate=1.0` + `/feedback` 点踩（手机号脱敏）<br/>• PG 挖掘 6 条四维归因 `context_failure` + 写屏蔽沙箱重放 `erp_sim.orders` 零变化（[Phase 4 Report](../.scratch/caishu-agentops-closed-loop/final-acceptance-report.md)） |
| **Phase 5: 生产级真闭环与 CI/CD 底座**<br/>`2026-11-28` | `VariantRegistry`（`control_v1` vs `canary_v2`）真实例隔离、后台异步 Shadow 写屏蔽接线、真实 `ttft_ms` + 崩溃遥测 + 全异步 `to_thread` DB、👍/👎 历史持久化回显、去自证化盲评校准 ($\kappa=1.0$) + `--mode live` 并发评测、`APP_ENV` 门禁、SSE 优雅停机排空、`Dockerfile` / `docker-compose.staging.yml`、`Makefile` & GitHub Actions `ci.yml` / `eval-live.yml` | `go test -race ./...` 全绿 | **零参数裸跑 `224 passed`** + **4 项变异反证 4/4 击杀** + `make ci` 全绿 | **DEV `67/72 (93.1%)`**<br/>**TEST `24/24 (100.0%)`**<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>`npm run build` 0 错<br/>Staging Compose 校验 `0` | **生产级真闭环全过**（4 轮 `deepseek-flash`）：<br/>• 主 `canary_v2` 真实 **TTFT = `1,433.27 ms`** + 后台异步 `control_v1` Shadow 双落盘（`erp_sim.orders` 零脏写）<br/>• `/history/{tid}/messages` 持久回显 `"feedback": "down"`<br/>• `run_funnel_eval --mode live --limit 2 --concurrency 2` 实测 `p95 = 5,903.87 ms` |

---

## 二、核心模块专项精度明细

### 1. 三层记忆检索离线基准（最新实测 `96` 题盲测，0 Token）
执行命令：`.venv/bin/python -m evals.memory_retrieval.run_memory_eval --split all`

| Split / 类别 | 用例数 | 通过率 | Recall@1 | Recall@3 | MRR@3 | 跨用户泄漏 |
|---|---:|---:|---:|---:|---:|---:|
| **DEV Total** | **72** | **64/72 (88.9%)** | — | — | — | **0** |
| └ `exact_code` | 12 | 12/12 | 83.3% | 100.0% | 0.917 | 0 |
| └ `code_variant` | 12 | 12/12 | 91.7% | 100.0% | 0.958 | 0 |
| └ `typo` | 12 | 12/12 | 91.7% | 100.0% | 0.958 | 0 |
| └ `synonym` | 12 | 10/12 | 75.0% | 83.3% | 0.792 | 0 |
| └ `recency_override` | 12 | 12/12 | 100.0% | 100.0% | 1.000 | 0 |
| └ `negative_isolation` | 12 | 6/12 (50.0%) | — | — | — | 0 |
| **TEST Total** | **24** | **21/24 (87.5%)** | — | — | — | **0** |
| └ `exact_code` | 4 | 4/4 | 100.0% | 100.0% | 1.000 | 0 |
| └ `code_variant` | 4 | 4/4 | 75.0% | 100.0% | 0.833 | 0 |
| └ `typo` | 4 | 4/4 | 100.0% | 100.0% | 1.000 | 0 |
| └ `synonym` | 4 | 3/4 | 75.0% | 75.0% | 0.750 | 0 |
| └ `recency_override` | 4 | 4/4 | 75.0% | 100.0% | 0.875 | 0 |
| └ `negative_isolation` | 4 | 2/4 (50.0%) | — | — | — | 0 |

### 2. 审查路由器精度基线（`200` 样本真实 API 对照）
来源：[evals/review_routing/results/paired-v1/REPORT.md](./review_routing/results/paired-v1/REPORT.md)

| 模型 | Split | 样本数 | 标签一致率 | 应审查召回率 | 误审率 | API 有效率 | P95 延迟 |
|---|---|---:|---:|---:|---:|---:|---:|
| `deepseek` | dev (all) | 80 | 97.50% | 95.00% | 0.00% | 100.00% | 1154.29 ms |
| `deepseek` | test (all) | 120 | 87.50% | 88.33% | 13.33% | 100.00% | 1133.06 ms |
| `jev` | dev (all) | 80 | 95.00% | 90.00% | 0.00% | 100.00% | 978.96 ms |
| `jev` | test (all) | 120 | 80.83% | 75.00% | 13.33% | 100.00% | 1245.79 ms |

---

## 三、省钱分层评测纪律（防无效烧 Token）

1. **Layer 1（0 Token 日常必跑，拦截 95%+ 回归）**：
   - `cd erp-go && go test -race ./...`
   - `.venv/bin/pytest`（覆盖 38/38 工具实调、26/26 图表真沙箱、9/9 技能、34/34 记忆、子图 HITL、RBAC/SoD 与租户隔离共 **198** 项）
   - `.venv/bin/python -m evals.memory_retrieval.run_memory_eval --split all`
   - `.venv/bin/python evals/golden_e2e/run_full_e2e.py --validate-only`
   - `cd frontend && npx tsc --noEmit && npm run build`
2. **Layer 2（节俭在线验尸，每次改动 <= 6 题）**：
   - 仅在 Layer 1 全绿后，使用 `deepseek-flash` 跑最小在线真链路（如 `verify_live_subagent_delegation.py`），并将结果追加至本台账第一表。
