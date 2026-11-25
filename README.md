# ERP-AGENT：企业级 AI 采购副驾驶（Copilot）

挂载在企业既有 ERP（金蝶 / 用友 / 科研院所物资系统）之前的 **AI 采购副驾驶（Copilot）**。专注自然语言检索、跨源比价、隔离沙箱报表画图、拟单与写前人工核对，严守「**AI 管分析与拟单提交，ERP 管审批流与事务账本**」的工业级边界。

---

## 核心架构与 6 大技术亮点

1. **权限继承 + 各自会话独立写前确认（ADR-0002）**
   - 对标 SAP Joule / Microsoft Dynamics 365 Copilot / 金蝶云苍穹：Agent 100% 继承当前登录用户的 JWT 角色（`buyer` / `approver` / `warehouse` / `admin`）做工具白名单物理裁剪；
   - 全部 8 个 ERP 写工具强制触发 `interrupt_on` 写前确认，由**会话合法持有者本人**在自己会话中确认（`approve` / `edit` / `reject`）；
   - `order_update_status` 强制执行 SoD 防自审自批校验（`created_by != current_user.user_id`），跨租户会话严格 `403` 隔离。
2. **四阶段 Harness 编排与混合路由**
   - `Thinking → Planning → Executing → Reviewing → Result` 状态机；
   - 寒暄/概念问答规则路由直接跳过 `RubricMiddleware`，`ReviewExecutionGate` 防止写操作后打回重放导致重复下单。
3. **主从智能体 + 渐进式采购技能（Progressive Skills）**
   - 主 Agent 协同 `procurement-analyst`、`procurement-order` 等子智能体，按需通过 `read_skill` 加载 8 个专项采购技能规范（比价、供应商评估、库存优化、报表生成等），不把长规则硬塞常驻系统提示词。
4. **最小暴露隔离报表沙箱（Fail-Closed）**
   - 仅同步公开 `src/skills/` 至容器 `/skills/`，**严禁上传任何后端源码或 `.env`**；
   - 默认 `ALLOW_UNSAFE_LOCAL_SHELL=false` 严格 Fail-Closed，Docker 不可用时立即抛出带原因的 `RuntimeError`，绝不退回宿主机裸跑。
5. **23 个强类型原子 MCP 工具 + 防腐适配层**
   - 保留物料(5)、库存(6)、供应商(5)、采购订单(7)共 23 个正交原子工具；
   - `order_create` / `order_update` 采用强类型 Pydantic 参数，支持业务编码（`part_code` / `order_number`）查询，写操作自动透传 `X-Idempotency-Key` / `X-Trace-Id` / `X-User-Id`，统一紧凑 JSON 序列化。
6. **100% 单一 PostgreSQL + Langfuse 全景脱敏可观测**
   - 智能体状态表（`public`）与 `erp-go` 仿真业务表（`erp_sim`）在单一 PostgreSQL 实例内按 Schema 逻辑隔离；
   - Langfuse 默认 `redacted_full` 模式：精准脱敏密码/Token/API Key/手机号，100% 透出提示词、Skill、记忆、MCP 入参/回执、沙箱脚本与 Rubric 扣分理由，配套 `evals/langfuse_flywheel.py` Bad Case 数据飞轮。

---

## 架构概览

```text
Next.js UI (:3000)
   │  Bearer JWT (HS256) + SSE (/api/chat/stream, /{thread_id}/resume)
   ▼
FastAPI Gateway (:8000) ──► PostgreSQL (:15432/erp, schema: public)
   │                           ├── agent_conversations / agent_display_messages
   │                           ├── agent_kv_store (WARM/COLD 三层记忆)
   │                           └── AsyncPostgresSaver (checkpoints)
   ├──► DeepAgent + Harness + 隔离 Docker 沙箱 (/skills/, /workspace/charts/)
   ├──► Langfuse 全景脱敏可观测 (X-Trace-Id 贯通)
   └──► FastMCP Server (:9000, 23 原子工具)
           │  RESTful + X-Idempotency-Key + X-Trace-Id + X-User-Id
           ▼
        外部企业 ERP (金蝶/用友/院所系统) 或 本地仿真靶机 erp-go (:8081, schema: erp_sim)
```

---

## 快速启动（纯 PostgreSQL + `erp-go` 仿真靶机）

### 1. 一键拉起 PostgreSQL 与 `erp-go` 仿真靶机

```bash
docker compose up -d
```

### 2. 启动 FastMCP 网关与 FastAPI 后端

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 终端 1：启动 FastMCP 网关 (:9000)
python -m src.mcp_server.server

# 终端 2：启动 FastAPI 服务 (:8000)
uvicorn src.api_view.web_main:app --host 0.0.0.0 --port 8000
```

### 3. 启动前端（可选）

```bash
cd frontend && npm install && npm run dev
```

---

## 核心文档与评测入口

- **领域词汇与架构决策**：[`GLOSSARY.md`](./GLOSSARY.md)、[`docs/adr/0001`](./docs/adr/0001-standard-erp-contract-and-postgresql-ssot.md)、[`docs/adr/0002`](./docs/adr/0002-agent-copilot-boundary-and-prewrite-hitl.md)
- **ERP 对接契约与金蝶/用友适配指南**：[`docs/ERP_INTEGRATION_CONTRACT.md`](./docs/ERP_INTEGRATION_CONTRACT.md)
- **Langfuse 全景脱敏观测与 Bad Case 飞轮**：[`docs/LANGFUSE.md`](./docs/LANGFUSE.md)
- **黄金验收与基准评测**：`evals/golden/`、`evals/bfcl/`、`evals/langfuse_flywheel.py`
