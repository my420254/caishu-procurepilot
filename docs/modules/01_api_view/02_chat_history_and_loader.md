# 01_api_view：SSE 流式对话网关、历史路由与 `AgentLoader` 会话管理

> **文件归属**：[`src/api_view/api/chat.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/api/chat.py)、[`src/api_view/api/history.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/api/history.py)、[`src/api_view/agent_loader.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/agent_loader.py)  
> **模块定位**：FastAPI 在线请求接入与流式编排调度中枢。负责将 LangGraph 三模式流（`messages` / `values` / `custom`）转换为前端 Next.js 消费的 SSE 协议事件，并通过用户级 `AgentSession` + 有界 LRU（上限 64）+ `run_lock` + `ContextVar` 实现安全隔离与并发串行保护。

---

## 一、模块职责与核心架构设计

### 1. 为什么采用 `AgentLoader` 有界 LRU 池 + 用户级 `run_lock`？
在早期单用户 Demo 中，全局共享单一 `agent` 实例存在两大致命问题：
1. **沙箱与临时目录冲突**：多个用户若共享同一个 Docker 沙箱，同时生成 `chart.png` 或编辑 `/workspace` 会互相覆盖；若用户并发连发两条消息，也会踩乱同一线程的 `ContextVar` 和沙箱 `/tmp`；
2. **无界缓存泄漏（P6 修复）**：按 `user_id` 无限缓存 `AgentSession` 会在长周期运行后把内存撑爆。

**工程解法**（见 [`agent_loader.py:20-144`](file:///home/yang/ERP-AGENT-open-source/src/api_view/agent_loader.py#L20-L144)）：
- **`AgentSession` 数据类**：为每位活跃用户封装独立 `agent` 图实例（绑定独立 `SandboxBackendProxy` 与中间件实例）以及专属 `run_lock: asyncio.Lock`；
- **`OrderedDict` 有界 LRU（默认 `MAX_AGENT_SESSIONS=64`）**：读取或命中时 `move_to_end(user_id)`；当会话数触及上限时，遍历寻址**跳过 `s.run_lock.locked()` 正处于流式在途状态的活跃会话**，仅淘汰真正空闲的陈旧会话并累计 `self.evicted_count`；
- **双重锁防冷启动并发重建**：使用 `_sessions_lock` 与按 `user_id` 分片的 `_session_build_locks`，同一用户冷启动连发两请求只会调一次 `asyncio.to_thread(self._build_agent_for_user, ...)` 构建 Docker 沙箱与 Agent。

### 2. 流式对话核心边界（`chat.py` + `history.py`）
- **身份强制覆写（不信请求体）**：`/api/chat/stream` 彻底忽略前端表单可能篡改的 `user_id`/`username`，只采用 JWT 中 `UserIdentity` 解析出的可信身份；
- **线程归属鉴权（`assert_thread_access`）**：访问 `/chat/state/{thread_id}`、`/chat/history/{thread_id}`、`/history/{thread_id}/messages` 或 `DELETE` 时，先查 PG `agent_conversations.user_id` 校验归属（仅 `admin` 允许跨人）；
- **审批职责分离（`assert_resume_permission`）**：`/api/chat/resume` 内置 SoD，普通采购员 `buyer` 仅能取消或补充信息，试图自批 `approve`/`edit` 返回 HTTP `403`。

---

## 二、核心类与 SSE 事件协议规范

### 1. SSE 下行事件集合
| SSE `event` 名 | 触发来源 | 关键字段 | 前端消费用途 |
| :--- | :--- | :--- | :--- |
| `thinking` | 流初始推送 | `{"status": "start"}` | 点亮 AI 思考动效 |
| `phase` | `values` 流 `state.phase` 变化 | `{"phase", "label"}` | 显示 Harness 阶段文案 (`PHASE_LABELS`) |
| `todos` | `values` 流待办变化 | `{"todos": [...]}` | 实时渲染采购任务待办列表 |
| `token` | `messages` 流 `AIMessageChunk` | `{"content": "..."}` | 打字机增量上屏（按名过滤内部 `grader`） |
| `tool_start` / `tool_end` | 工具调用生命周期 | `{"tool", "args"/"output"}` | 展示 ERP / 沙箱工具执行卡片 |
| `interrupt` | `values` 流 `__interrupt__` / `interrupts` | `{"interrupts": [...]}` | 弹出缺参追问框或人工审批决策卡 |
| `done` | 流结束收尾 | `{"thread_id", "interrupted"}` | 通知是否处于挂起等待恢复状态 |

---

## 三、SSE 双流调度与 `ContextVar` 隔离时序图

```mermaid
sequenceDiagram
    autonumber
    actor WebClient as "Next.js前端"
    participant ChatAPI as "api/chat.py"
    participant AuthMod as "auth.py (JWT/SoD)"
    participant Loader as "AgentLoader (LRU<=64)"
    participant SessObj as "AgentSession (run_lock)"
    participant CtxBind as "SandboxHolder & RuntimeContext"
    participant GraphStream as "LangGraph (astream subgraphs=True)"

    WebClient->>ChatAPI: POST /api/chat/stream (Bearer JWT)
    ChatAPI->>AuthMod: get_current_user() 验签并提取不可伪造 user_id/role
    ChatAPI->>Loader: get_session(user_id, username)
    alt OrderedDict 未命中
        Loader->>Loader: 抢分片 build_lock 并在线程池创建 Agent (超64个则淘汰非锁定LRU)
    end
    Loader-->>ChatAPI: 返回专属 AgentSession

    ChatAPI->>SessObj: await session.run_lock.acquire() (同一用户串行防踩/workspace)
    ChatAPI->>CtxBind: bind_sandbox(user_id) & bind_runtime(user_id, store)<br/>+ sandbox_manager.acquire_lease(user_id)
    ChatAPI-->>WebClient: sse_event("thinking", start)

    ChatAPI->>GraphStream: astream(..., stream_mode=["messages", "values", "custom"], subgraphs=True)
    alt mode == "values" (优先检测中断)
        GraphStream-->>ChatAPI: 返回 state (含 __interrupt__ / todos / phase)
        ChatAPI->>ChatAPI: 按 signatures 去重发出 phase / todos / interrupt 事件
    else mode == "messages"
        GraphStream-->>ChatAPI: 返回 token chunk 或 tool_calls 帧
        ChatAPI->>ChatAPI: 过滤内部 rubric_grader 文本，累积 assistant_content
        ChatAPI-->>WebClient: sse_event("token" / "tool_start" / "tool_end")
    end

    Note over ChatAPI,CtxBind: 即使客户端中途断开也确保 finally 安全归还全部资源
    ChatAPI->>Loader: save_display_messages & save_conversation & save_harness_trace (PG)
    ChatAPI->>CtxBind: reset_sandbox / reset_runtime / release_lease
    ChatAPI->>SessObj: session.run_lock.release()
    ChatAPI-->>WebClient: sse_event("done", interrupted=bool)
```

---

## 四、关键源码逐段解析

1. **为什么 `values` 检测要在 `messages` 之前，且同时兼容 `__interrupt__` 与 `interrupts`？**
   - `LangGraph` 在触发 `GraphInterrupt` 的瞬间，同一超步产生的状态字典在最新运行时中键名为 `"__interrupt__"`，而历史版本或部分测试替身使用 `"interrupts"`。我们在 `chat.py` 同时读取两者并递归解包 `.value`，提取 `action_requests` 载荷构造审批卡片；只有在整段流中确实没有未决中断且非异常退场时，`done` 才会发送 `interrupted: false`。
2. **`_display_messages` 为什么独立存一张 PG 表（`agent_display_messages`），不直接从 LangGraph Checkpoint 读？**
   - LangGraph Checkpoint 存的是面向模型推理的全量状态（包含冗余系统消息、`ToolMessage` 原文 JSON、内部 `rubric_grader` 多轮重试过程等），直接吐给前端聊天框会把用户界面塞满系统提示和内部调试 JSON；单独持久化精炼后的用户/助手/展示型工具卡片 `agent_display_messages`，实现了**模型推理状态与 UI 展示消息彻底解耦**。
3. **释放锁与租赁资源的异常安全保障**：
   - 无论 `astream` 正常完结、上游 LLM 抛出超时异常还是浏览器关闭标签页触发 `CancelledError`，`stream_chat_response` 都会在 `finally` 中成对调用 `reset_runtime`、`reset_sandbox`、`sandbox_manager.release_lease(user_id)`，并确保 `session.run_lock.release()`（配合 `rate_limit.py` 归还全局并发槽位），从根源消除连接与并发槽位泄漏。

---

## 五、常见陷阱与面试提问点

- **陷阱**：如果在线程池同步构造完 `Agent` 后直接往 `OrderedDict` 插入而不跳过在途会话直接 `popitem(last=False)`，会驱逐掉正在长时间生成报告的高频活跃用户会话实例。**解决**：`next((k for k, s in self._sessions.items() if not s.run_lock.locked()), None)`。
- **高频面试题**：
  1. `AgentSession.run_lock` 与 `rate_limit.py` 全局并发上限（32）各管什么？能否合并？（前者管**同用户多请求串行防共享容器目录覆盖**；后者管**全服务防刷和背压保护**，互不替代。）
  2. `ContextVar` 在 FastAPI 异步生成器 SSE 中为什么能精准把沙箱 Proxy 和 Store 隔离开而不污染别的并发协程？（`asyncio` 每个 `Task` 启动时拷贝独立 `Context`，且借助显式 `token = bind_*(...)` + `finally: reset_*(token)` 在协程挂起与恢复间自动隔离。）
