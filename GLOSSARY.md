# 采枢（CaiShu · ProcurePilot）领域词汇表

挂载在企业既有 ERP（如金蝶云星空/苍穹、用友 BIP/NC 或科研院所物资系统）之前的 **AI 采购副驾驶（Copilot）**。采枢专注自然语言寻源查询、跨源比价、断网沙箱报表生成、拟单与写前人工核对，严守「**采枢管分析与拟单提交，外部 ERP 管审批流与事务账本**」的第一性原理边界。

## Language

**采枢（CaiShu / ProcurePilot）**:
本仓库交付的企业级智能采购副驾驶系统名称（涵盖 Next.js 角色工作台、FastAPI 接入网关、DeepAgents/LangGraph 核心编排、断网分析沙箱与 FastMCP 防腐适配层），用于明确区分“AI 采购副驾驶”与“甲方底层 ERP 系统”。
_Avoid_: 把智能体本身称作自研 ERP 系统

**权限继承（Inherited Permissions / Role-Scoped Tools）**:
对标 SAP Joule、Microsoft Dynamics 365 Copilot 与金蝶云苍穹的工业标准：采枢自身不拥有超越当前登录员工的独立权限，而是 100% 继承外部 ERP 认证签发的员工角色（`buyer` 采购员、`approver` 审批主管、`warehouse` 库管员、`admin` 管理员），按角色白名单物理裁剪会话级可用工具集与内置技能（如 `buyer` 无审批与出入库工具；`approver` 可提单/改单并在自身独立会话中执行一级审批但受 SoD 硬校验防自批；`warehouse` 继承只读查询与出入库工具，物理隔离下单、审批与公网比价，且不挂载空壳订单子代理）。
_Avoid_: 跨人钻进他人私聊线程代点按钮、采购员或主管自建自批

**任务级主从隔离（Task-Scoped SubAgent Isolation / Dual-Context Defense）**:
在用户级 RBAC 之上叠加的第二层正交安全与上下文工程边界（`1 主控 + 2 专员`）：主 Agent 仅保留单跳轻量只读查询、记忆/技能治理、`task` 调度与基础台账/出入库原子操作，**物理剥离外网与重报表工具以及订单交易写工具**；外网寻源与 26 类图表/文档生产强制下沉至 **0 写权限**的 `procurement-analyst` 子图（阻断外部不可信网页间接提示词注入直连写接口，并隔离万字分析噪声），采购单补全、创建、修改与审批强制下沉至 **0 外网抓取工具**的 `procurement-order` 子图。
_Avoid_: 主 Agent 同时挂载全量外网抓取与订单写工具绕过子 Agent、向无订单权限的 `warehouse` 暴露空壳订单子代理

**写前人工确认（Pre-Write HITL）**:
任何角色调用会修改外部 ERP 数据的 8 个写工具前，由 LangGraph 在**当前操作人自己的会话**中暂停并弹出确认卡片，待本人核对确认（`approve`/`edit`/`reject`）后再执行提交；只防大模型幻觉误写，绝不跨人串线程。
_Avoid_: 跨用户强行恢复他人会话、采购员确认自己草稿单被 `403` 死锁拦截

**企业 ERP 对接契约（Standard ERP RESTful Contract）**:
采枢 `src/mcp_server/` 防腐层与外部企业级 ERP（金蝶/用友/研究所物资系统）交互的标准 RESTful 资源接口、员工认证接口（`/api/auth/login`）、业务编码规范（`partCode`/`orderNumber`）、写操作幂等透传键（`X-Idempotency-Key`）与统一错误码约定。
_Avoid_: FastAPI 跨 Schema 直查外部 ERP 数据库表、把 ERP 财务过账塞进智能体

**金蝶/外部 ERP 仿真靶机（`erp-go` External ERP Simulator）**:
仓库内置的外部企业 ERP 本地仿真替身（`erp-go`，独占 `erp_sim` Schema），模拟金蝶/用友系统的物料、供应商、库存、采购单状态机、DTM 幂等屏障与员工账密认证，仅用于未接入甲方真实系统前的本地演示与自动化验收；生产环境直接替换 `ERP_BASE_URL` 接入甲方金蝶/用友网关。
_Avoid_: 把 `erp-go` 当作采枢核心业务后端、在 Python 侧直连 `erp_sim` 表

**显式工具矩阵（38 Explicit Agent Tools = 23 MCP + 15 Custom `@tool`）**:
采枢向主 Agent 装配的全量显式工具集合（角色裁剪前共 **38 个**）：由 FastMCP 暴露的 **23 个正交原子 ERP 工具**（物料 5、库存 6、供应商 5、订单 7）与本仓库自研的 **15 个本地自定义 `@tool` 工具**（12 个业务/沙箱/记忆/联网工具 + `SkillCatalog` 定义的 3 个渐进式技能目录 `@tool`：`list_skills`、`read_skill`、`read_skill_resource`）组成，外加 `CompositeBackend` 挂载的沙箱文件与 `execute` 原语。
_Avoid_: 多个业务动作焊死成黑盒大工具、工具数量口径前后不一

**采购技能剧本（Procurement Skills）**:
按需三层渐进披露加载的内置作业规范（共 **9 个**：`skill-management` + 8 个采购与分析专项技能），指导主从智能体组合原子工具与沙箱 `pandas` 完成复杂研判。
_Avoid_: 全量规则硬塞常驻系统提示词、重复注入冗余操作手册

**断网报表沙箱（Offline Report Sandbox）**:
基于预打包 `erp-sandbox:latest` 镜像运行的 7 层加固 Docker 容器环境（`network_mode="none"` 彻底断网、只读根文件系统、`seccomp` 白名单、容器预热池）；只同步公开 `src/skills/`，严禁打包上传后端源码或 `.env`，Docker 不可用或读写失败时严格 Fail-Closed 报错，绝不静默退回宿主机本地目录。
_Avoid_: 容器内运行时联网 `pip install`、静默回退宿主机文件系统、用截断文本管道传输大体积二进制图表

**全景脱敏可观测（Redacted Full Observability）**:
通过 Langfuse（默认 `redacted_full`）实时记录四阶段 Harness 流转、提示词、Skill 披露、记忆召回、工具完整入参与回执、沙箱脚本与审查判定，精准脱敏密钥/Token/密码/手机号，支撑 Bad Case 导出与回归飞轮。
_Avoid_: 过时的 `metadata_only` 零正文描述、吞掉异常的 `except: pass`
