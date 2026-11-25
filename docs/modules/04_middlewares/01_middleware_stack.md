# 04_middlewares：15 层洋葱模型中间件栈全解与严格时序约束

> **文件归属**：[`src/agent/middlewares/`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares/stock_idempotency.py) 全目录 10 文件 + [`src/agent/harness.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/harness.py) + [`src/agent/progressive_skills.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/progressive_skills.py)  
> **模块定位**：ERP 智能体的精密控制切面层。将“幂等键补齐、容器健康自愈、混合审查路由、上下文/WARM 记忆注入、渐进 Skills 目录与同步、偏好抽取与情节遗忘、三态熔断以及执行后补救审查”全部拆分为单职责可测试的 `AgentMiddleware` 并按严格入栈/出栈序组合。

---

## 一、中间件执行全景与洋葱模型顺序表

在 [`main_agent.py:356-384`](file:///home/yang/ERP-AGENT-open-source/src/agent/main_agent.py#L356-L384) 中共注册了 **15 个中间件（13 个自定义/Harness + 2 个框架调用上限护栏）**。LangChain Middleware 遵守典型洋葱语义：
* `before_agent`：**正序（1 $\rightarrow$ 15）** 执行；
* `wrap_model_call` / `awrap_model_call` & `awrap_tool_call`：按注册外到内包裹每一跳 LLM 与工具调用；
* `after_agent`：**严格逆序（15 $\rightarrow$ 1）** 收尾！

| 注册序号 | 中间件类名 | 核心生命周期钩子 | 核心职责与设计要点 |
| :---: | :--- | :--- | :--- |
| 1 | `StockIdempotencyMiddleware` | `awrap_tool_call` | 拦截 `inventory_inbound` / `inventory_outbound`，强制注入 **`tool_call["id"]` $\rightarrow$ `request_id`** 对接 Go `dtmcli` 屏障防双扣 |
| 2 | `SandboxHealthMiddleware` | `before_agent` | 定时（`30s`）探活 Docker 容器；故障时触发重建、`Proxy` 热替换与 `_rehydrate` 回填代码与技能 |
| 3 | `HarnessPhaseMiddleware` | `before_agent` / `after_model` / `after_agent` | 驱动 `phase` 状态机、`ReviewPolicy` 混合路由（DeepSeek/JEV）、清理历史过期自动 rubric |
| 4 | `ContextInjectionMiddleware` | `before_agent` / `after_agent` | 将当前用户 `user_id`/`username`/工作区摘要按轮注入可控状态区 |
| 5 | `WarmMemoryMiddleware` | `wrap_model_call` / `awrap_model_call` | 从 `PostgresKVStore` 动态读取不超过 `4000` 字符的 WARM 偏好摘要填入系统提示占位槽 |
| 6 | `ProgressiveSkillsMiddleware` | `wrap_model_call` / `awrap_model_call` | 实时聚合内置 + 用户安装技能元数据，按 `SLOT` 替换注入目录（体积减 **86%**） |
| 7 | `SkillsSyncMiddleware` | `before_agent` | 哈希比对并增量将本地 `SKILL.md` 同步到沙箱 `/skills` |
| 8 | `UserSkillsRestoreMiddleware` | `before_agent` | 从 `PostgresKVStore`（`persisted-skills`）把用户自定义安装的技能恢复回容器 |
| 9 | `MemoryUpdateMiddleware` | `after_agent` | 轮后规则 + 轻 LLM 抽取高置信度个人偏好写回 WARM（经 `MemoryKeeper` 消解冲突） |
| 10 | `MemoryConsolidationMiddleware` | `after_agent` | 情节归档进 COLD（BM25+衰减索引）及定期触发过期记忆遗忘清理 |
| 11 | `SandboxCircuitBreakerMiddleware` | `awrap_tool_call` | 基于 `pybreaker` 保护 10 个沙箱/画图/报告工具：连续 `3` 次失败跳闸 OPEN（`60s` 半开恢复） |
| 12 | **`SafeRubricMiddleware`** | `after_agent` | 继承框架 `RubricMiddleware`，若 `rubric` 存在则调独立 Grader 打分，不通过自动打回重写（至多 3 轮） |
| 13 | **`ReviewExecutionGate`** | `after_agent` | **紧跟在 12 之后**！逆序先执行，检查本轮真实信号若漏审则立刻注入补救 `rubric` 给 12 消费 |
| 14 | `ModelCallLimitMiddleware` | 框架内置 | 限制单次运行模型调用上限（默认 `MAX_MODEL_CALLS=50`），防死循环耗尽经费 |
| 15 | `ToolCallLimitMiddleware` | 框架内置 | 限制单次运行工具调用上限（默认 `MAX_TOOL_CALLS=30`） |

---

## 二、核心洋葱流转时序图（展示逆序纠偏与熔断协同）

```mermaid
sequenceDiagram
    autonumber
    participant HarnessMW as 3 HarnessPhaseMiddleware
    participant WarmSkillMW as 5/6 WarmMemory & Skills(模型包装)
    participant IdempMW as 1 StockIdempotency(工具包装)
    participant BreakerMW as 11 SandboxBreaker(工具包装)
    participant AgentLoop as LLM & 工具运行核心
    participant GateMW as 13 ReviewExecutionGate(after逆序先行)
    participant GraderMW as 12 SafeRubricMiddleware(after逆序后行)
    participant MemOutMW as 9/10 MemoryUpdate & Consolidation

    HarnessMW->>HarnessMW: before_agent: 混合路由判定 decision (skip/review)
    AgentLoop->>WarmSkillMW: wrap_model_call 请求 LLM
    WarmSkillMW-->>AgentLoop: 动态注入最新 WARM 记忆 + 精简技能目录
    AgentLoop->>IdempMW: awrap_tool_call 调用 inventory_outbound
    IdempMW->>AgentLoop: 强填 request_id = tool_call["id"] (Go DTM 防双扣)
    AgentLoop->>BreakerMW: awrap_tool_call 调用 generate_chart
    alt pybreaker 连续失败 < 3 次
        BreakerMW-->>AgentLoop: 放行执行沙箱容器画图
    else pybreaker OPEN 状态
        BreakerMW-->>AgentLoop: 直接短路返回友好降级报错，不卡沙箱
    end

    Note over GateMW,MemOutMW: after_agent 阶段严格按逆序 13 -> 12 -> 10 -> 9 执行
    GateMW->>GateMW: 检查本轮 turn_start 后 tool_calls / 错误信号
    alt 原路由 skip 但实际发生了写动作或错误
        GateMW->>GraderMW: 事后补救！动态写入补检 rubric
    end
    GraderMW->>GraderMW: 若 rubric 非空则评审打分 (不满足打回重做)
    MemOutMW->>MemOutMW: 从最终高可信对话中抽取偏好写 WARM / 归档 COLD
```

---

## 三、三个易踩坑的架构工程细节

1. **为什么 `pybreaker` 在异步 `awrap_tool_call` 中没有使用自带 `@breaker.call_async`？**
   - 看 [`sandbox_breaker.py:78-97`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares/sandbox_breaker.py#L78-L97)：`pybreaker` 官方的异步调用包装 `call_async` 强依赖 `tornado.gen`！在纯 FastAPI / AsyncIO 环境中直接调用会抛出 `ImportError` 或不兼容异常。我们直接手工驱动底层状态机 **`self._breaker.state.before_call` / `_handle_success()` / `_handle_error()`**，同时享有原生的 3 态转换线程安全锁与监听器，零多余依赖。
2. **`SafeRubricMiddleware` 与 `ReviewExecutionGate` 的逆序因果关系**：
   - `ReviewExecutionGate` 必须声明在 `SafeRubricMiddleware` **后面**。因为在 `after_agent` 逆序阶段，系统先回调 `ReviewExecutionGate` 翻看自 `_review_start` 后的新增消息是否含计算/写入/工具报错；若触发补救条件则修改 `state["rubric"]`，紧接着出栈执行的 `SafeRubricMiddleware` 就能当场读取该补救 `rubric` 并拦停输出进行修订！
3. **`WarmMemory` 与 `MemoryUpdate` 的同轮一致性**：
   - `WarmMemoryMiddleware` 在 `wrap_model_call` 运行（模型每次发请求实时拉 PG 最新偏好并限定 4000 字符槽位），而 `MemoryUpdateMiddleware` 在整轮安全收尾 `after_agent` 抽取新偏好，配合 `MemoryKeeper` 单写入入口避免并发覆写覆盖。

---

## 四、面试常见追问

1. **为什么把 `SandboxCircuitBreakerMiddleware` 的失败列表限制在 `SANDBOX_TOOLS` 10 个工具，而不包住 MCP 采购工具？**
   - 容器进程卡死或 `seccomp` 被拒时反复调 `run_code`/`generate_chart` 极易卡死整条对话流；而 Go 采购 API `order_create`/`part_query` 自身带 HTTP 超时和确定性业务异常（如“零件不存在 400”、“库存不足 409”），业务异常不属于基础设施宕机，如果误把“连续输入 3 次缺库存报错”算进熔断跳闸，会把正常的业务反馈错误封杀 60 秒！因此精确限定作用域至关重要。
2. **`MemoryUpdateMiddleware` 提取偏好会不会把用户说错又反悔、或者外部爬虫返回的一句话误记为长期偏好？**
   - 仅提取人类用户真实表达的消息并经冲突消解规则与 `MemoryKeeper` 持久化；在独立记忆回归集 `test_memory_layer` 中 **34/34 项全过**。
