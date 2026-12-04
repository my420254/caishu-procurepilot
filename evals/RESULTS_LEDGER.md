# 采枢（CaiShu）全仓库测试与精度演进台账

> **唯一事实源**：本文件沉淀全仓库 **确定性单测/集成回归、离线检索与路由精度、以及真模型在线联调实测数据**，确保每次内核或提示词演进都有可复现的横向对比基线。

---

## 一、全版本横向演进总览

| 阶段 / 日期 | 核心架构变更 | Go 测试 (`erp-go`) | Pytest 自动化回归 | 记忆检索精度 (DEV / TEST) | 工具 & 技能 & 前端 | 真模型在线实测结果 (`deepseek-flash`) |
|---|---|---|---|---|---|---|
| **历史基线**<br/>`2026-10-11` / `10-23` | 初版业务闭环与混合审查路由评测 | — | 组件回归 `7/7`、记忆 `8/8` | — | — | **业务集**：`36/36`（12 场景×3 变体）<br/>**审查路由**：DeepSeek `dev 97.50% / test 87.50%`；JEV `dev 95.00% / test 80.83%` |
| **Phase 1: 沙箱与预热收敛**<br/>`2026-11-27` | 沙箱二进制 I/O、26/26 真图表 + CJK 字体、9/9 断网技能、防死循环 + 12/12 上限、`:8010` 启动预热、JWT 看图/下载、38/38 工具核验 | `go test ./...` 全绿 | `152 passed` + `memory_layer 34/34` | DEV `64/72 (88.9%)`<br/>TEST `21/24 (87.5%)`<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>`tsc --noEmit` 0 错 | **6 道在线测试全过**：预热后 TTFT = `1,766.9 ms`，PNG `>15KB` 无截断，采购单 `PO-LIVE-F61B96` 落库 |
| **Phase 2: 契约与租户纯化**<br/>`2026-11-27` | 修复 `interrupt`/`/resume`/`/state` 契约、`install_skill` 与 `/api/download/` 租户隔离、清退空壳中间件与僵尸脚本、零忽略 `pytest` | `go test -race ./...` 全绿 | `195 passed` | DEV `64/72 (88.9%)`<br/>TEST `21/24 (87.5%)`<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>`npm run build` 0 错 | **UI 契约真链路全过**：`interrupt(order_create)` → `/resume` 落库 `PO-CLEAN-937182`，跨租户下载 `404` |
| **Phase 3: 主从双层权限隔离**<br/>`2026-11-28` | RBAC × 任务级主从隔离：主控剥离 9 个专属工具、`warehouse` 裁剪订单专员、子图 `interrupt` Checkpoint 与 `toolCalls` 落库修复 | `go test -race ./...` 全绿 | `198 passed` | DEV `64/72 (88.9%)`<br/>TEST `21/24 (87.5%)`<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>`npm run build` 0 错 | **双轨真链路全过**：单跳快查 `["part_get"]` 零子代理委派；下单委派子图 `PO-SUB-45B78C` 落库 |
| **Phase 4: 记忆提纯与可观测飞轮**<br/>`2026-11-28` | 记忆 IDF 特异性覆盖度门禁 + 强型号区分、分层黄金集 `golden_200.jsonl`、粘性 A/B + `ShadowWriteShield`、PG 遥测 + 👍/👎 反馈 + 脱敏归因重放 | `go test -race ./...` 全绿 | `213 passed` | **DEV `67/72 (93.1%)`**<br/>**TEST `24/24 (100.0%)`**<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>`npm run build` 0 错 | **飞轮真链路全过**：`canary_v2` 路由生效、隐式纠错反标、手机号脱敏挖掘与写屏蔽沙箱重放零脏写 |
| **Phase 5: 容器编排与 CI/CD 底座**<br/>`2026-11-28` | `VariantRegistry` 实例隔离、异步后台 Shadow、真实 `ttft_ms` + 崩溃遥测、反馈持久化、`APP_ENV` 门禁、SSE 优雅停机排空、Staging Compose 与 GitHub Actions | `go test -race ./...` 全绿 | `224 passed` + `make ci` 全绿 | **DEV `67/72 (93.1%)`**<br/>**TEST `24/24 (100.0%)`**<br/>`cross_user_leak = 0` | `38/38` 工具<br/>`9/9` 技能<br/>Staging 4 镜像构建通过 | **在线真链路全过**：主 `canary_v2` TTFT = `1,433.27 ms` + 异步 Shadow 落盘零脏写，反馈刷新回显，云端 GitHub Actions 全绿 |
| **Phase 6: 第一性原理内核瘦身与 Streamable HTTP MCP 升级**<br/>`2026-12-02` | 清退外网动态装包/`JevRouter`/旧兼容壳（纯代码净删 `-2,845` 行，全仓净删 `-61,945` 行）、升级官方单端点 `Streamable HTTP (/mcp)` + Header 隐式透传 + 结果体积瘦身、提示词去冲突 + 单跳免审快路、200 题种子对齐 + 真多轮/盲评引擎、`docker-socket-proxy` 隔离 + 五阶段 CI/CD（含 GHCR 发布） | `go test -race ./...` 全绿（含读写零信任令牌门禁） | **`218 passed`** + 5/5 变异反证全杀 + `make ci` 全绿 | **DEV `67/72 (93.1%)`**<br/>**TEST `24/24 (100.0%)`**<br/>`cross_user_leak = 0` | **`36/36` 工具**<br/>**`8/8` 技能**<br/>Staging 6 服务 + `npm run build` 0 错 | **这次没测（`BLOCKED`）**：调用 `https://api.deepseek.com` 返回 `HTTP 402 Insufficient Balance`（`request_id: 4c4a347f-d9ec-495d-9a06-8bc218d24c5d`）；充值后执行 `make eval-live` 即可补跑 |
| **Phase 7: 深模块收敛与第一性原理提示词/技能深化**<br/>`2026-12-04` | 删 12 个悬空脚本/浅层透传壳/死分支（`fetcher.py`、`scraper.py`、`skills_sync.py`、`embeddings.py`、`run_config.py`、3 碎片记忆中间件、`env_utils.py`、3 沙箱透传壳），收敛为 `MemoryMiddleware` + 深沙箱后端 + 表驱动 26 图表/文档（`src` 净减 `1,102` 行，全仓 `-1,549` 行）；重写 8 大公式化 `SKILL.md`、四层因果提示词、订单写前五重硬核验链与 `ProgressiveSkills` 工具集过滤 | `go test -race ./...` 全绿 | **`217 passed`** + `make ci` 全绿 | **DEV `67/72 (93.1%)`**<br/>**TEST `24/24 (100.0%)`**<br/>`cross_user_leak = 0` | **`36/36` 工具**<br/>**`8/8` 技能**<br/>`release_gate PASSED` (200/200) + `npm run build` 0 错 | **这次没测（`BLOCKED`）**：`DEEPSEEK_API_KEY` 余额不足沿用上轮阻塞说明 |

---

## 二、核心模块当前实测基线明细

### 1. 三层工作记忆检索基准（`96` 题实测，0 Token）
执行命令：`PYTHONPATH=. .venv/bin/python -m evals.memory_retrieval.run_memory_eval --split all`

| Split / 类别 | 用例数 | 通过率 | Recall@1 | Recall@3 | MRR@3 | 跨用户泄漏 |
|---|---:|---:|---:|---:|---:|---:|
| **DEV Total** | **72** | **67/72 (93.1%)** | — | — | — | **0** |
| └ `exact_code` | 12 | 12/12 | 91.7% | 100.0% | 0.958 | 0 |
| └ `code_variant` | 12 | 12/12 | 100.0% | 100.0% | 1.000 | 0 |
| └ `typo` | 12 | 11/12 | 83.3% | 91.7% | 0.875 | 0 |
| └ `synonym` | 12 | 9/12 | 66.7% | 75.0% | 0.708 | 0 |
| └ `recency_override` | 12 | 12/12 | 100.0% | 100.0% | 1.000 | 0 |
| └ `negative_isolation` | 12 | 11/12 (91.7%) | — | — | — | 0 |
| **TEST Total** | **24** | **24/24 (100.0%)** | — | — | — | **0** |
| └ `exact_code` | 4 | 4/4 | 100.0% | 100.0% | 1.000 | 0 |
| └ `code_variant` | 4 | 4/4 | 100.0% | 100.0% | 1.000 | 0 |
| └ `typo` | 4 | 4/4 | 100.0% | 100.0% | 1.000 | 0 |
| └ `synonym` | 4 | 4/4 | 100.0% | 100.0% | 1.000 | 0 |
| └ `recency_override` | 4 | 4/4 | 75.0% | 100.0% | 0.875 | 0 |
| └ `negative_isolation` | 4 | 4/4 (100.0%) | — | — | — | 0 |

### 2. 审查路由器历史对照基线（`200` 样本真实 API 对照，`jev` 已清退）
来源：`evals/review_routing/results/paired-v1/REPORT.md`（注：Phase 6 已删除外置 `JevRouter` 双跳旁路，收敛为「确定性单跳免审快筛 + `deepseek` 主模型轻量兜底」两级路由）

| 模型 | Split | 样本数 | 标签一致率 | 应审查召回率 | 误审率 | API 有效率 | P95 延迟 |
|---|---|---:|---:|---:|---:|---:|---:|
| `deepseek` | dev (all) | 80 | 97.50% | 95.00% | 0.00% | 100.00% | 1154.29 ms |
| `deepseek` | test (all) | 120 | 87.50% | 88.33% | 13.33% | 100.00% | 1133.06 ms |

### 3. Phase 6 代码净减重与五维变异反证审计（`2026-12-02`）
- **代码净减重统计**：
  - 全仓总变更：`150+ files changed`，净删除约 **`61,900+` 行**（彻底清退 `evals/{bfcl,golden,business,memory_agent_e2e}`、`jev_router.py`、`skill_management.py`、`user_skills_restore.py`、`src/skills/main/skill-management/` 与各类历史兼容壳）；
  - 纯源码变更（`*.py` / `*.go` / `*.yaml` / `*.yml`，含新增的 3 套公共边界测试）：`+2,869 / -5,714` 行，**纯代码净删 `2,845` 行**。
- **五维破坏性变异反证（Mutation Check）**：
  1. `M1`（`mcp_client` 吞错返回 `[]`）→ `test_kernel_failclosed_and_abort.py` 捕获（`exit_code=1`）并还原；
  2. `M2`（`mcp-server` 旁路 `MCP_INTERNAL_TOKEN` 校验）→ `test_mcp_typed_contract.py` 捕获（`exit_code=1`）并还原；
  3. `M3`（禁用 `plain_lookup` 单跳免审快路）→ `test_prompt_and_grader_fastpath.py` 捕获（`exit_code=1`）并还原；
  4. `M4`（`--mode live` 跳过前置轮次 `turns[:-1]`）→ `test_evals_funnel_and_golden200.py` 捕获（`exit_code=1`）并还原；
  5. `M5`（`APP_ENV=staging` 放行缺失 `MCP_INTERNAL_TOKEN`）→ `test_production_cicd_and_agentops.py` 捕获（`exit_code=1`）并还原。

---

## 三、自动化验证命令（与 `Makefile` 一致）

1. **日常全栈确定性门禁（0 Token，`make ci`）**：
   - `make test-go`：`cd erp-go && go test -race ./...`
   - `make test-py`：运行全量 218 项 Python 行为单测与集成测试（覆盖 36 显式工具实调、26 图表沙箱、8 内置技能、记忆层、Streamable HTTP MCP、RBAC/SoD 与租户隔离）
   - `make gate-offline`：`run_full_e2e.py --validate-only` + `python -m evals.release_gate`
   - `make test-fe`：`cd frontend && npx tsc --noEmit && npm run build`
2. **真模型多轮与盲评裁判评测（按需触发，`make eval-live`）**：
   - `LIMIT=8 CONCURRENCY=2 make eval-live`（含同 `thread_id` 多轮指代与 `--live-judge` 真实结构化裁判校准）
