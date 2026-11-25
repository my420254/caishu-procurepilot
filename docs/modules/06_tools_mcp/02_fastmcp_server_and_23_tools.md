# 06_tools_mcp：FastMCP SSE 协议网关、连接池客户端与 23 个 ERP 接口映射

> **文件归属**：[`src/mcp_server/server_main.py`](file:///home/yang/ERP-AGENT-open-source/src/mcp_server/server_main.py)、[`server_config.py`](file:///home/yang/ERP-AGENT-open-source/src/mcp_server/server_config.py)、[`http_base.py`](file:///home/yang/ERP-AGENT-open-source/src/mcp_server/http_base.py)、[`src/mcp_server/tools/`](file:///home/yang/ERP-AGENT-open-source/src/mcp_server/tools/order_tools.py)（4 域模块）、[`src/agent/tools/mcp_client.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/mcp_client.py)  
> **模块定位**：连接 DeepAgent 大脑与 Go `erp-go` 交易服务的标准化 MCP（Model Context Protocol）协议桥梁。对外以 SSE（Server-Sent Events）方式在 `:9000` 端口统一暴露 23 个供应链工具；对内通过复用连接池的 `ERPHttpClient` 单例访问 Go REST 微服务，并在 Agent 消费端配备指数退避重试与 5 分钟 TTL 缓存。

---

## 一、架构定位与协议解耦优势

### 1. 为什么加一层独立的 FastMCP Server？
1. **领域服务与 AI 协议隔离**：Go `erp-go`（`:8081`）只专注强事务 SQL、DTM 屏障、HTTP 鉴权与缓存，保持零 AI Prompt 侵入；FastMCP 则专门承载面向模型的自然语言 Docstring 契约、字段别名对齐（如把 Python 蛇形命名转成 Go 驼峰参数）与统一 JSON 序列化。
2. **双侧弹性护城河**：
   - **Agent 消费侧（`mcp_client.py`）**：`MultiServerMCPClient` 连接开启 `tenacity` 3 次指数退避（1s -> 2s -> 4s，封顶 10s）、`cachetools.TTLCache(maxsize=4, ttl=300)` 防止每轮对话重复拉取 Schema，并在请求头注入 `current_trace_headers()`（Langfuse/Trace 上下文），且在 MCP 宕机时**优雅降级返回空列表**保证基础对话不中断；
   - **MCP 网关侧（`http_base.py`）**：使用全局单例 `ERPHttpClient`（`max_connections=20`, `max_keepalive_connections=10`）复用 TCP/HTTP 长连接，过滤空参数后调用 Go 后端并统一归一化 JSON/文本错误结构。

---

## 二、23 个 MCP 工具完整映射清单

| 业务域 | 注册函数 (`tools/*.py`) | Tool 数量 | 全部标准 MCP 工具名 | 对应 Go HTTP 端点范围 |
| :--- | :--- | :---: | :--- | :--- |
| **供应商** | `register_supplier_tools` | **5** | `supplier_query`, `supplier_page`, `supplier_get`, `supplier_create`, `supplier_update_status` | `/api/suppliers/*` |
| **零部件** | `register_parts_tools` | **5** | `part_query`, `part_search`, `part_by_supplier`, `part_page`, `part_create` | `/api/parts/*` |
| **采购订单** | `register_order_tools` | **7** | `order_create`, `order_update`, `order_page`, `order_get`, `order_search_details`, `order_statistics`, `order_update_status` | `/api/orders/*` |
| **库存台账** | `register_inventory_tools` | **6** | `inventory_warning`, `inventory_page`, `inventory_check`, `inventory_inbound`, `inventory_outbound`, `inventory_get` | `/api/inventory/*` |
| **总计** | 4 个注册模块 | **23** | **严格对齐 YAML 子 Agent 权限白名单** | **覆盖 Go 路由 `/api/*` 全量 23 接口** |

---

## 三、SSE 协议发现与工具调用全链路时序图

```mermaid
sequenceDiagram
    autonumber
    participant MainInit as create_main_agent()
    participant McpClient as mcp_client.py (TTL=300s)
    participant McpServer as FastMCP Server (:9000 SSE)
    participant HttpPool as ERPHttpClient (httpx复用池)
    participant GoBackend as erp-go (:8081)

    Note over MainInit,McpServer: 阶段一：启动/首轮连接拉取 23 工具契约
    MainInit->>McpClient: load_mcp_tools_sync()
    alt _tools_cache 未命中或已过期
        McpClient->>McpServer: 建立 SSE 长连接 (tenacity 最多 3 次指数退避)
        McpServer-->>McpClient: 下发 23 个标准化 Function Schema
        McpClient->>McpClient: 写入 TTLCache("erp", ttl=300s)
    end
    McpClient-->>MainInit: 返回 23 个 LangChain BaseTool 对象

    Note over MainInit,GoBackend: 阶段二：运行期工具调度 (以库存出库为例)
    MainInit->>MainInit: StockIdempotencyMiddleware 注入 request_id=tool_call.id
    MainInit->>McpClient: 调用 inventory_outbound(part_id, qty, request_id)
    McpClient->>McpServer: SSE 调用 tools/call (透传 trace_headers)
    McpServer->>HttpPool: erp_client.post("/api/inventory/outbound", payload)
    HttpPool->>GoBackend: 复用 Keep-Alive 连接发送 POST 请求
    GoBackend-->>HttpPool: 返回标准化 {code, message, data}
    HttpPool-->>McpServer: _handle_response 归一化非200或非JSON异常
    McpServer-->>MainInit: 返回格式化 UTF-8 JSON 字符串供模型解析
```

---

## 四、核心源码分析与常见问题

1. **`load_mcp_tools_sync()` 如何安全跨越同步与异步事件循环？**
   - `create_main_agent()` 是在线程池 (`asyncio.to_thread`) 或同步脚本里被调用的，但底层 `MultiServerMCPClient` 是全异步客户端。[`mcp_client.py:72-92`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/mcp_client.py#L72-L92) 自动检测 `asyncio.get_running_loop()`：若当前线程已有正在运行的事件循环，单开单线程 `ThreadPoolExecutor` 执行 `asyncio.run(...)` 并设 30s 超时防止阻塞死锁；否则直接 `asyncio.run`。
2. **注意 `invalidate_cache()` 与 `TTLCache` 的作用域协同**：
   - 查看 [`mcp_client.py:95-100`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/mcp_client.py#L95-L100)：当工具定义切换至 `_tools_cache = TTLCache(...)` 后，`load_mcp_tools(force_refresh=True)` 可强制穿透刷新，运维若升级了 FastMCP 接口列表可配合清缓存生效。

---

## 五、常见陷阱与面试提问点

- **常见陷阱**：FastMCP 独立进程运行，因此在 `server_config.py` 启动时务必自行调用 `load_dotenv(...)` 显式加载根目录 `.env`，否则独立运行时获取不到正确的 `ERP_BASE_URL` 和端口环境变量。
- **高频面试题**：为什么在 `ERPHttpClient` 中采用进程级全局单例（连接池复用），而 LLM 实例 (`get_llm`) 却按 `thinking` 配置按需创建？（HTTP 客户端池持有底层 TCP/Socket 等高昂操作系统资源，复用可避开频繁三次握手与 TIME_WAIT 耗尽；而 ChatModel 主要轻量封装无状态鉴权与采样参数，需针对主思考模型与路由非思考模型灵活异构构建。）
