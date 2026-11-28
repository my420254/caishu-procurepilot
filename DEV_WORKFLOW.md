# 采枢（CaiShu）工程开发工作流（精简生产版）

> **唯一事实源原则**：AI 改代码只需读取 **全局 [GEMINI.md](/home/yang/GEMINI.md) + 本仓 [GLOSSARY.md](./GLOSSARY.md) / `docs/adr/`**，具体实现直接读目标源码与测试，全量自动化门禁以 **`Makefile` 与 `.github/workflows/`** 为唯一事实源，严禁维护静态复述源码的“毒文档”或手抄长串测试命令。

## 一、产品定位与物理边界

- **采枢（CaiShu · ProcurePilot）**：挂载于企业既有 ERP（金蝶云星空/苍穹、用友 BIP/NC、研究所物资系统）之前的 **AI 采购副驾驶**。
- **核心铁律**：「**采枢管寻源比价、数据精算与拟单核对；外部 ERP 管审批流转、库存锁扣与财务账本**」。
- **`erp-go/` 的唯一定位**：内置外部 ERP 契约仿真靶机（独占 PostgreSQL `erp_sim` Schema，默认 `:8081`），仅用于本地开箱演示与 CI 集成回归；采枢自身运行态表严格收敛于 `public` Schema。

## 二、核心活文档与自动化门禁索引

| 层级 | 唯一事实源 | 职责 |
|---|---|---|
| **全局防作弊红线** | [GEMINI.md](/home/yang/GEMINI.md) | Fail-Closed、零假数据、既有测试与黄金集只读、最小 Diff |
| **领域模型与契约** | [GLOSSARY.md](./GLOSSARY.md) / [docs/adr/](./docs/adr/) / [ERP_INTEGRATION_CONTRACT.md](./docs/ERP_INTEGRATION_CONTRACT.md) | 领域术语、38 显式工具与 9 技能边界、外部 ERP 对接契约 |
| **本地快速自测** | [Makefile](./Makefile)（`make test-fast` / `make check`） | 开发期秒级增量 TDD 单测与本地门禁复现 |
| **CI/CD 自动化门禁** | `.github/workflows/ci.yml` & `eval-live.yml` | Push/PR 自动执行 Go 竞态、Python 全集、前端生产构建、黄金集三层漏斗与在线并发评测 |
| **评测历史账本** | [evals/RESULTS_LEDGER.md](./evals/RESULTS_LEDGER.md) | 各里程碑离线基准与真模型评测精度对比台账 |

## 三、开发与发布闭环（Local Fast Loop + CI Full Gate）

1. **本地开发（秒级闭环）**：针对当前修改模块执行局部 **Red → Green → Refactor（TDD）** 与核心边界变异反证（`pytest src/test/test_<module>.py`），无需每改一行手跑耗时数分钟的重型构建。
2. **合并门禁（CI 自动兜底）**：提交代码触发 `.github/workflows/ci.yml` 在干净容器内自动跑通全栈门禁与 `evals/release_gate.py`；涉及 Prompt / 路由 / 模型变更时由 `eval-live.yml`（或 `make eval-live`）并发运行 `golden_200.jsonl` 写屏蔽真模型评测。
3. **灰度与线上飞轮（Rollout & Flywheel）**：通过 `VariantRegistry` + `/api/ops/flags` 执行会话粘性金丝雀 A/B 分流（`1% -> 5% -> 20% -> 100%`）与后台写屏蔽影子流量验证，线上显隐式负向信号经脱敏四维归因后回流至 `golden_200.jsonl`。
