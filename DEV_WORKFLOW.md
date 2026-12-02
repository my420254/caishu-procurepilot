# 采枢（CaiShu）工程开发工作流

> **唯一事实源原则**：AI 研发与重构只需读取 **全局 [GEMINI.md](/home/yang/GEMINI.md) + 本仓 [GLOSSARY.md](./GLOSSARY.md) / [docs/adr/](./docs/adr/)**，具体实现直接读目标源码与测试；全量自动化门禁以 **[Makefile](./Makefile) 与 [.github/workflows/](.github/workflows/)** 为唯一事实源，严禁维护复述源码细节的静态毒文档。
> （注：`docs/采枢CaiShu全栈架构与面试实战指南.md` 仅供人工阅读复习，不作为研发规范或架构事实源。）

## 一、产品定位与物理边界

- **采枢（CaiShu）**：外挂在公司既有 ERP（金蝶云星空、用友 BIP/NC、院所物资系统）前面的**智能采购协同工作台**。
- **核心边界**：「**采枢管查数、比价分析、沙箱制表与拟单核对；既有 ERP 管正式审批流、库存锁扣与财务总账**」。
- **`erp-go/` 的唯一定位**：内置外部 ERP 接口仿真靶机（独占 PostgreSQL `erp_sim` Schema，默认 `:8081`），仅用于本地开箱体验与自动化集成测试；采枢自身状态表全部位于 `public` Schema。

## 二、核心活文档与自动化门禁索引

| 层级 | 唯一事实源 | 职责 |
|---|---|---|
| **全局工程红线** | [GEMINI.md](/home/yang/GEMINI.md) | Fail-Closed、零假数据、防作弊与公共接口（Seam）测试演进准则、最小 Diff |
| **领域模型与契约** | [GLOSSARY.md](./GLOSSARY.md) / [docs/adr/](./docs/adr/) / [ERP_INTEGRATION_CONTRACT.md](./docs/ERP_INTEGRATION_CONTRACT.md) | 领域术语、架构决策记录、外部 ERP 防腐层与内网鉴权契约 |
| **SDD 规格与工单** | `.scratch/<feature-slug>/spec.md` & `issues/<NN>-<slug>.md` | 复杂改动先沉淀规格与有序纵向切片工单，再逐单闭环 |
| **本地快速自测** | [Makefile](./Makefile)（`make test-fast` / `make ci`） | 开发期秒级增量 TDD（`Red -> Green -> Refactor`）与本地全量门禁复现 |
| **CI/CD 自动化门禁** | `.github/workflows/ci.yml` & `eval-live.yml` | Push/PR 自动执行 Go 竞态、Python 全集、前端生产构建、Compose 校验与按需真模型评测 |
| **评测演进台账** | [evals/RESULTS_LEDGER.md](./evals/RESULTS_LEDGER.md) | 各阶段确定性门禁、记忆检索精度与真模型联调实测台账 |

## 三、研发与上线闭环（SDD -> TDD -> CI Gate -> Canary/Shadow）

1. **规格先行（SDD）**：涉及跨模块或内核改造时，先按 `to-spec` / `to-tickets` 在 `.scratch/<slug>/` 下明确硬边界、公共测试 Seam 与工单依赖顺序。
2. **局部快循环（TDD + Mutation Check）**：在模块公共接口（Seam）上执行 `Red -> Green -> Refactor`，按「替换而非叠加」原则清退耦合私有属性或源码字面量的旧测试，并对核心分支做变异反证。
3. **合并门禁（CI 自动兜底）**：推送触发 `.github/workflows/ci.yml` 在干净容器内跑通 `make ci`；涉及提示词、路由或模型策略变更时，通过 `make eval-live` 或云端 `eval-live.yml` 跑多轮真模型评测。
4. **灰度与坏例回流**：通过 `VariantRegistry` + `/api/ops/flags` 执行会话粘性 A/B 分流与写屏蔽影子对比，线上显隐式负向样本经脱敏归因与沙箱重放验证后沉淀至黄金回归集。
