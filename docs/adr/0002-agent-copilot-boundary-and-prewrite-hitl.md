# 企业级权限继承（Inherited Permissions）与各自会话独立写前确认闭环

- **Status**: Accepted

## Context

原本地迭代在 `src/api_view/auth.py` 中错误采用了“采购员提交草稿卡在自己会话里 → 拦截采购员本人 `403` → 指望主管进入采购员私聊线程代点确认”的反模式，同时 `assert_thread_access` 又禁止跨人访问会话，造成无法闭环的权限死锁。对标 **SAP Joule、Microsoft Dynamics 365 Copilot 与金蝶云苍穹（AI 苍穹）** 的企业级标准架构，AI 智能体绝不跨人共享会话，也不应拥有超越当前登录用户的越权工具。

## Decision

1. **权限继承（Enterprise SSO / JWT Token → Role-Scoped Tool Filtering + ERP 侧二次校验）**：
   - 生产环境由企业统一认证（金蝶 / OAuth2 / OIDC SSO）签发当前登录员工的 Bearer Token（本地开源演示由 `auth.py` 模拟签发）；FastMCP 网关保留全部 23 个标准原子工具，Agent 会话 100% 继承当前登录用户的 JWT 角色权限（三权分立 `buyer` / `approver` / `warehouse` + `admin`）做工具白名单物理裁剪：
     - **`buyer`（采购员）**：15 个只读查询 + `order_create`（提 `status=0 待审核` 草稿）+ `order_update`（改草稿）+ 分析画图/比价/记忆工具；**不挂载且运行期禁止调用** `order_update_status`、`inventory_inbound/outbound`、`supplier_create/update_status`、`part_create`。
     - **`approver`（审批主管）**：15 个只读查询 + `order_create`（自身亦可提草稿）+ `order_update`（审单时按框架协议微调待审单单价/数量）+ `order_update_status`（在**主管自己的独立会话**中执行一级审批 `0→1` 或驳回）+ 分析画图/比价工具；**且强制执行 SoD 硬校验（`制单人 created_by == 当前审批人 user_id` 时一律返回 `403` 拒绝自审自批，须由同级审批人审批）**。
     - **`warehouse`（仓管员）**：15 个只读查询 + `inventory_inbound` + `inventory_outbound` + 分析查询工具（管物不批钱）。
     - **`admin`（管理员）**：具备全量 23 个原子工具与运维权限（用于系统管理与全功能演示）。
2. **各自会话独立闭环的写前人工确认（Pre-Write HITL）**：
   - 任何角色在**自己的会话**中触发所属权限范围内的写工具时，均通过 LangGraph `interrupt_on` 弹出写前确认卡，由**会话合法持有者本人**核对参数后点击 `approve` / `edit` / `reject` 放行，彻底消除“采购员提交草稿被 `403` 死锁”的 Bug；
   - 严格保持跨租户会话隔离（用户 B 严禁读取、删除或恢复用户 A 的任何会话，返回 `403`）；
   - 采购员在自己会话提交 `status=0` 待审单即结束；主管既可在金蝶/用友等外部 ERP 后台审批，也可在**主管自己的 AI 会话**中查询待审单、做价格风险分析并经本人确认后调用 `order_update_status` 放行，100% 满足采批职责分离（SoD）且不越权、不死锁。
3. **外部 ERP 事务归属不变**：单据多级会签流转规则、幂等防重拦截、并发防超卖锁仍归外部 ERP（金蝶/用友/院所系统及本地 `erp-go` 仿真靶机）；Agent 只忠实透传结构化参数与 `request_id`。
