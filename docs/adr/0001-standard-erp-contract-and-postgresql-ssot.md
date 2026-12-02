# 标准化外部 ERP 防腐契约、仿真靶机定位与单一 PostgreSQL 底座

- **Status**: Accepted

采枢（CaiShu）定位为「外挂在既有 ERP 前面的智能采购协同工作台 + 标准 MCP 防腐适配层」，绝不替代公司既有 ERP（如金蝶云星空、用友 BIP/NC 或院所物资系统）。确立三条不可逆架构边界：

1. **防腐适配层 + 可替换仿真靶机**：真实交付永远以既有 ERP 的官方 API 与统一认证为准；`src/mcp_server/` 作为防腐层将异构 ERP 接口映射为稳定的 23 个业务工具（更换底层 ERP 只需改防腐映射层，Agent 编排核心不动）。仓库内置 `erp-go` 仅作为本地演示与 CI 集成测试仿真靶机。
2. **单一 PostgreSQL 持久化底座**：会话历史、LangGraph 检查点（`AsyncPostgresSaver`）、三层工作记忆与轮次遥测统一存储于 PostgreSQL `public` Schema；本地同库运行 `erp-go` 靶机时，通过独立 `erp_sim` Schema 物理隔离，禁止 Python 侧跨 Schema 直查外部 ERP 表。
3. **断网沙箱最小暴露与 Fail-Closed**：报表与图表脚本统一在预打包依赖与中文字体的断网 Docker 沙箱（`network_mode="none"`、只读根系统）中执行，仅同步公开 `src/skills/` 目录；沙箱不可用时直接报错阻断，默认严禁退回宿主机 Shell 执行。
