# ERP 智能采购助手

挂载在企业既有 ERP（如金蝶、用友或科研院所物资系统）之前的 **AI 采购副驾驶（Copilot）**。智能体专注自然语言查询、跨源比价、隔离沙箱报表生成、拟单与写前人工核对，严守「AI 管分析与拟单提交，ERP 管审批流与事务账本」的第一性原理边界。

## Language

**权限继承（Inherited Permissions / Role-Scoped Tools）**:
对标 SAP Joule、Microsoft Dynamics 365 Copilot 与金蝶云苍穹的工业标准：AI 智能体自身不拥有超越当前登录用户的独立权限，而是 100% 继承登录用户的 ERP 角色（`buyer` 采购员、`approver` 审批主管、`admin` 管理员），按角色白名单动态裁剪可用工具集（例如 `buyer` 仅可用只读查询 + 拟单/改草稿，绝不暴露或放行 `order_update_status` 审批权限；`approver` 可在**自己的独立会话**中查询待审单、做风险比价分析并执行审批）。
_Avoid_: 跨人钻进他人私聊线程代点按钮、采购员自建自批

**写前人工确认（Pre-Write HITL）**:
任何角色调用会修改外部 ERP 数据的写工具前，由 LangGraph 在**当前操作人自己的会话**中暂停并弹窗核对明细，待本人确认（`approve`/`edit`/`reject`）后再执行提交；只防大模型幻觉误操作，绝不跨人串线程。
_Avoid_: 跨用户强行恢复他人会话、采购员确认自己草稿单被 `403` 死锁拦截

**企业 ERP 对接契约（Standard ERP RESTful Contract）**:
本系统与外部企业级 ERP（金蝶/用友/研究所物资系统）交互的标准 RESTful 资源接口、业务编码规范（`partCode`/`orderNumber`）、写操作幂等透传键（`request_id`）与统一错误码约定。
_Avoid_: 绑定闭源 Java 表结构、把 ERP 审批与财务过账塞进智能体

**ERP 仿真靶机（`erp-go` Local Sim Server）**:
仓库内置的标准化本地测试与开源演示替身（`erp-go`），严格实现《企业 ERP 对接契约》，用于在未接入甲方真实 ERP 前让开源用户与自动化测试一键跑通全链路；生产环境直接替换 `ERP_BASE_URL` 接入真实 ERP。
_Avoid_: 自行重造替代甲方生产财务系统、无状态写死假 JSON

**原子采购工具（Atomic MCP Tools）**:
通过 FastMCP 暴露的 23 个正交最小业务动作单元（涵盖物料、库存、供应商、采购订单四大域），采用强类型结构化参数（禁用手拼 JSON 字符串），供不同采购技能剧本像乐高一样自由组合。
_Avoid_: 多个流程焊死成黑盒大工具、`order_data: str` 裸字符串参数

**采购技能剧本（Procurement Skill）**:
按需渐进披露加载的专项采购作业规范（共 8 个，含比价、供应商评估、采购分析等），指导主从智能体组合原子工具完成复杂研判。
_Avoid_: 全量规则硬塞常驻系统提示词

**隔离报表沙箱（Isolated Report Sandbox）**:
供智能体运行数据分析与生成 26 类可视化图表、结构化报表文件的 7 层加固 Docker 容器环境；只同步公开 `src/skills/`（严禁打包上传后端源码），沙箱不可用时必须 Fail-Closed 显式报错，绝不退回宿主机裸跑。
_Avoid_: 上传整个后端代码仓库进沙箱、静默降级 `LocalShellBackend`

**全景脱敏可观测（Redacted Full Observability）**:
通过 Langfuse 实时记录四阶段 Harness 流转、完整系统与子智能体提示词、Skill 披露、记忆召回、MCP 原子工具完整入参与回执、沙箱代码、审查打分理由与真实报错堆栈，仅精准脱敏密钥/Token/密码/手机号，支撑 Bad Case 挖掘、黄金集回流与 Prompt 对比迭代。
_Avoid_: `metadata_only` 全空白节点、吞掉异常的 `except: pass`
