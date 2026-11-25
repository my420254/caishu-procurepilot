# 02_agent_core：主智能体组装（7步流水线）、三路后端与 YAML 子代理隔离

> **文件归属**：[`src/agent/main_agent.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/main_agent.py)、[`src/agent/config.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/config.py)、[`src/agent/subagents/loader.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/subagents/loader.py)、[`src/agent/subagents/configs/`](file:///home/yang/ERP-AGENT-open-source/src/agent/subagents/configs/procurement_order.yaml)  
> **模块定位**：ERP 采购智能体的核心装配车间。`create_main_agent()` 严格按照 7 步顺序将 DeepSeek 模型、三路路由 `CompositeBackend`、35+ 全量工具、声明式只读/订单子 Agent、15 层洋葱中间件栈与 `AsyncPostgresSaver` 装配为可执行状态图 `CompiledStateGraph`。

---

## 一、架构定位与核心设计原则

### 1. 为什么用 `CompositeBackend` 分路径分流，而不是全部读写同一份本地磁盘？
智能体运行中既需要隔离的容器执行 Python 脚本与画图，又需要把长期记忆与用户安装技能跨容器重建持久化到 PostgreSQL：
* **默认根路径 `/` 与 `/workspace` $\rightarrow$ `SandboxBackendProxy`**：路由到用户专属 7 层加固 Docker 容器；
* **`/memories/` $\rightarrow$ `StoreBackend`**：按 `(user_id,)` 隔离直接持久化到 `PostgresKVStore`（`agent_kv_store`）；
* **`/persisted-skills/` $\rightarrow$ `StoreBackend`**：按 `("persisted-skills", user_id)` 隔离存储用户后续通过对话在线安装的定制技能，保证容器销毁重建后还能无感恢复。

### 2. Fail-Closed 容器兜底与非思考路由分离
* **LLM 与 Grader 双非思考默认设置（[`main_agent.py:209-211`](file:///home/yang/ERP-AGENT-open-source/src/agent/main_agent.py#L209-L211)）**：`create_main_agent` 构建主模型 `get_llm(thinking=False)` 与评审模型 `grader_llm = get_llm(thinking=False)`，防止 DeepSeek 在强结构化 `tool_choice` 场景拒绝参数及思考拖慢普通查库存几十秒；
* **Fail-Closed Docker 沙箱底线**：如果 `sandbox_manager.get_sandbox(...)` 抛错且未显式开启 `ALLOW_UNSAFE_LOCAL_SHELL=true`，直接抛出 `RuntimeError` 中断启动，**拒绝静默降级至宿主机 `LocalShellBackend`**。

---

## 二、`create_main_agent()` 7 步装配全景流转

```mermaid
flowchart TD
    Step1["1 初始化非思考 DeepSeek LLM & Grader 模型"] --> Step2["2 构建稳定沙箱代理 SandboxBackendProxy<br/>异常时默认 Fail-Closed 抛错拒退宿主机"]
    Step2 --> RouteBackend["装配 CompositeBackend 三路后端:<br/>默认->Docker / /memories/->PG / /persisted-skills/->PG"]
    RouteBackend --> Step3["3 全量工具汇聚 (35+):<br/>23个MCP + 10自定义 + 2记忆 + 3技能读取"]
    Step3 --> Step4["4 YAML 加载子 Agent & 权限切片:<br/>procurement-analyst(只读) / procurement-order(审批写)"]
    Step4 --> Step5["5 组装 15 层洋葱中间件栈:<br/>13个自定义(幂等/健康/路由/记忆/Skills/审查) + 2个限额"]
    Step5 --> Step6["6 拼接 MAIN_SYSTEM_PROMPT + 记忆说明 + 委派契约 + Skill目录槽位"]
    Step6 --> Step7["7 调用 create_deep_agent<br/>注入 INTERRUPT_ON_TOOLS + AsyncPostgresSaver + PostgresKVStore"]
```

---

## 三、YAML 声明式子 Agent 隔离与 `interrupt_on` 原理

### 1. 主-子 Agent 工具与审批隔离矩阵

| Agent 角色 | 工具集合边界 | `interrupt_on` / 核心职责 |
| :--- | :--- | :--- |
| **主 Agent (`procurement-main-agent`)** | 具备全量工具视图 + 子 Agent 委派权 + 全局规划与 Todo | 主导 Harness 阶段转换、全局规划与兜底 `INTERRUPT_ON_TOOLS` (`order_create`/`order_update`) |
| **采购分析师 (`procurement-analyst`)** | `part_*`, `supplier_*`, `order_get/page/statistics`, `inventory_*`（除入出库）+ `generate_chart` | **完全只读**：物理剔除建单/改单/出入库写工具；负责比价汇总、图表分析与标准 Markdown 输出契约 |
| **采购订单专家 (`procurement-order`)** | `order_create`, `order_update`, `order_get`, `order_page`, `order_update_status`, `request_order_info`, `part_get / supplier_search` | **写前必停**：缺失要素调 `request_order_info` 中断补单；提交建单/改单/改状态时由 YAML `interrupt_on` 物理挂起审批 |

### 2. 输出契约强约束（`build_output_contract_prompt`）
[`src/agent/subagents/loader.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/subagents/loader.py#L80-L108) 自动把 YAML 中的 `output_format.sections`（例如订单专家的 `operation_type / order_summary / status / approval_needed / next_steps`）渲染为子 Agent 提示词末尾的**强制输出契约**，缺少任一分节将被主 Agent 的 `SafeRubricMiddleware` 打回返工。

### 3. 主-子 Agent 协同与沙箱恢复联调时序图

```mermaid
sequenceDiagram
    autonumber
    participant MainGraph as 主Agent (Planning/Executing)
    participant Delegate as 委派上下文协议
    participant SubOrder as 子Agent: procurement-order
    participant SandboxHealth as SandboxHealthMiddleware
    participant ProxyBox as SandboxBackendProxy

    MainGraph->>Delegate: 汇总已抽取实体 extracted_data (防子Agent重复问)
    MainGraph->>SubOrder: 委派下单任务 (仅可见订单域10个工具 + 技能读取器)
    alt 执行期间检测到 Docker 容器掉线
        SandboxHealth->>ProxyBox: 原子热替换底层 Docker 连接句柄 (_swap)
        SandboxHealth->>SandboxHealth: 触发 _rehydrate_after_sandbox_rebuild 回填代码与用户Skills
    end
    SubOrder->>SubOrder: 严格按 output_format 组装结构化回执
    SubOrder-->>MainGraph: 返回 operation_result 触发主 Agent Review 核验
```

---

## 四、常见陷阱与面试提问点

- **陷阱 1（双重加载风险）**：新版 `deepagents >= 0.7` 自带了内置 `SkillsMiddleware`；在 `create_deep_agent` 里必须传 **`skills=None`**（由项目自定义 `ProgressiveSkillsMiddleware` 处理支持中文路径的三层按需披露），否则会发生同一目录被双重读取塞爆系统提示词的故障（见 [`main_agent.py:403-411`](file:///home/yang/ERP-AGENT-open-source/src/agent/main_agent.py#L403-L411)）。
- **陷阱 2（后端签名变更）**：`deepagents >= 0.7` 不再接受 lambda factory，必须直接传入初始化完成的 `CompositeBackend` 实例；且注册给 `sandbox_holder.set_sandbox()` 的必须是稳定的 **`SandboxBackendProxy`** 包装层，绝对不能直接注册原始裸连接，避免重建容器后持有旧引用的工具报错失效。
- **高频面试题**：为什么给 `get_llm(thinking=False)` 关闭推理思考（CoT）来跑主查表与审查模型？（开 `thinking` 不仅在结构化输出 `with_structured_output` + `tool_choice` 时会遭到部分 DeepSeek API 版本拒收，还会将简单查单拉长至数十秒。）
