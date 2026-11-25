# 标准化企业 ERP 对接契约、仿真靶机定位与单一 PostgreSQL 底座

- **Status**: Accepted（其中原涉及“跨角色审批”之表述由 ADR-0002 明确纠正并收口）

本系统的核心交付边界为「挂在企业既有 ERP 前面的 AI 采购副驾驶 + 标准 MCP 适配层」，而非替代甲方既有商业/自研 ERP（如金蝶、用友或科研院所物资系统）。确立三条基础架构边界：
1. **防腐层适配架构 + 可替换靶机**：真实企业交付中，永远以**甲方既有 ERP（金蝶/用友/研究所物资系统）给出的真实接口文档为准**；`src/mcp_server/` 作为防腐适配层，负责将外部异构 ERP API 翻译为 Agent 稳定的 23 个原子工具（对接新 ERP 只需改 `src/mcp_server/` 映射层，Agent 核心零改动）。仓库提供的《ERP MCP 适配接入指南与默认 RESTful 参考契约》与内置 `erp-go` 仅作为默认参考实现与开箱演示/自动化测试靶机。
2. **单一 PostgreSQL 持久化底座**：智能体侧会话、LangGraph 检查点（`AsyncPostgresSaver`）与三层记忆存储（`AsyncPostgresStore`）100% 收口至 PostgreSQL；彻底清退历史 MongoDB 兼容壳（`mongodb_store.py`）与过时流水账文档；同库部署仿真靶机时，通过 Schema 逻辑隔离智能体表（`public`）与仿真 ERP 业务表（`erp_sim`）。
3. **隔离报表沙箱最小暴露与 Fail-Closed**：Docker 沙箱只挂载/同步 `src/skills/` 与图表产物目录，绝不打包上传后端源码；沙箱异常或安全策略失效时必须直接报错阻断，默认禁止回退 `LocalShellBackend` 宿主机裸跑。
