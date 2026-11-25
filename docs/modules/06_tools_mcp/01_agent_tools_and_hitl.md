# 06_tools_mcp：Agent 本地工具体系与双模 HITL 中断机制全景剖析

> **文件归属**：[`src/agent/tools/hitl_tools.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/hitl_tools.py)、[`mcp_client.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/mcp_client.py)、[`memory_tools.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/memory_tools.py)、[`skill_management.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/skill_management.py)、[`chart_generator.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/chart_generator.py)、[`document_generator.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/document_generator.py)、[`download_sandbox_file.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/download_sandbox_file.py)、[`web_search.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/web_search.py)、[`web_fetch.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/web_fetch.py)
> **联动模块**：[`runtime_context.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/runtime_context.py)、[`sandbox_holder.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/sandbox_holder.py)、[`main_agent.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/main_agent.py)、[`chat.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/api/chat.py)、[`auth.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py)
> **模块定位**：主 Agent 与子 Agent 除 ERP 业务 RPC 之外的“全套手脚”，涵盖多轮信息补全 HITL、MCP 工具拉取、记忆检索、图表/文档沙箱产出、文件提取、联网搜索与远程 Skill 安全安装。
> **推荐阅读顺序**：工具子系统第 1 篇（建议接着阅读 [FastMCP Server 桥接协议剖析](./02_fastmcp_server.md)）

---

## 一、架构定位与选型考量：为什么工具层必须遵循“ContextVar 隔离 + 沙箱边界 + 双模 HITL”？

在 FastAPI 多租户并发场景下，LangChain 工具对象是在 [`create_main_agent`](file:///home/yang/ERP-AGENT-open-source/src/agent/main_agent.py#L267-L285) 阶段一次性绑定到图实例上的全局函数对象。一旦多个用户同时发起 SSE 流式请求，工具层设计稍有不慎就会出现**跨用户数据串库、沙箱逃逸、或高危操作无审批直通**三大生产事故。因此 9 个工具模块整体围绕三条核心原则构建：

### 1. 请求级 `ContextVar` 注入，绝不在工具闭包里写死用户状态
- 若在创建工具时把 `user_id`、`store` 或 Docker `sandbox` 闭包进模块全局变量，并发请求中 A 用户的工具会直接把文件写到 B 用户容器或污染 B 用户记忆。
- 本仓库在 [`runtime_context.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/runtime_context.py#L20-L37) 和 [`sandbox_holder.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/sandbox_holder.py#L17-L51) 通过 Python `ContextVar` 实现协程级隔离：每次 SSE 流在 [`stream_chat_response`](file:///home/yang/ERP-AGENT-open-source/src/api_view/api/chat.py#L113-L115) 获取用户锁并调用 `bind_sandbox` + `bind_runtime`，`finally` 阶段无条件 `reset_*`。`memory_tools`、`skill_management`、`chart_generator`、`document_generator`、`install_skill` 均在执行瞬间从当前协程上下文动态读取归属。

### 2. 图表/技能安装优先进 Docker 沙箱，不靠大模型瞎猜宿主机路径
- `generate_chart` 在沙箱 `/workspace/charts/` 执行动态 `matplotlib` 脚本并**拒绝降级到宿主机**（沙箱不可用直接报错）；
- `install_skill` 下载外网压缩包后，绝不直接写入宿主机 `src/skills/`，而是必须先推入沙箱临时目录 `/tmp/_skill_install_<name>` 完成 YAML frontmatter 与安全扫描，验证通过后再同步宿主机、沙箱正式目录 `/skills/custom/<name>/` 与用户级 Store。

### 3. 双模 HITL（Human-in-the-Loop）：区分“缺字段引导补全”与“高危写操作审批”
- **信息补全型（工具内主动 `interrupt()`）**：订单必填字段缺失时，[`request_order_info`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/hitl_tools.py#L138-L195) 在工具内部通过 `langgraph.types.interrupt()` 循环挂起、正则/JSON 解析用户补充并重校验，最多支持 5 轮交互。
- **权限审批型（图节点声明式 `interrupt_on`）**：`order_create`、`order_update`（及子 Agent `order_update_status`）由 [`config.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/config.py#L86-L89) 与 [`procurement_order.yaml`](file:///home/yang/ERP-AGENT-open-source/src/agent/subagents/configs/procurement_order.yaml#L54-L71) 配置 `interrupt_on`，结合 [`auth.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py) 的 RBAC 职责分离（`approver` / `admin` 才能 `approve`，普通 `buyer` 自批返回 `403`）。

---

## 二、9 大工具模块全景矩阵

| 文件 | 暴露的 `@tool` / 公共函数 | 核心机制与依赖 | 隔离与降级策略 |
| :--- | :--- | :--- | :--- |
| [`hitl_tools.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/hitl_tools.py) | `request_order_info` | `langgraph.types.interrupt()` + 5 轮校验循环 + 多行/多物料正则解析 | 依托 `AsyncPostgresSaver` 持久化断点，支持跨实例恢复 |
| [`mcp_client.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/mcp_client.py) | `load_mcp_tools` / `load_mcp_tools_sync` / `invalidate_cache` | `MultiServerMCPClient` (SSE) + `tenacity` 3 次退避 + `TTLCache(300s)` | 透传 Trace 头；失败返回 `[]`，Agent 降级为纯对话/本地工具 |
| [`memory_tools.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/memory_tools.py) | `read_memory` / `remember` | `MemoryKeeper` + `runtime_context` (`store`, `user_id`) | Store 不可用时返回友好中文提示；禁止手动写入 `episodic` |
| [`skill_management.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/skill_management.py) | `list_user_skills` | 检索 `("persisted-skills", user_id)` 命名空间 | 仅统计当前用户持久化 Skill，按第一级目录聚合计数 |
| [`chart_generator.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/chart_generator.py) | `generate_chart` | `sandbox_holder.get_sandbox()` 沙箱内运行 `matplotlib` 输出 PNG | **Fail-Closed**：沙箱不可用直接报错，绝不回退宿主机执行 |
| [`document_generator.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/document_generator.py) | `generate_document` / `generate_table_report` | 支持 `markdown/html/csv/json/text` 五种格式 | 优先写沙箱 `/workspace/output/`；无沙箱或失败时回退本地 `src/download` |
| [`download_sandbox_file.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/download_sandbox_file.py) | `download_sandbox_file` / `list_sandbox_files` | Docker SDK `base64` 抽取容器文件写宿主机 `src/download` | 返回 `/api/download/{filename}`；Docker 不可用回退本地路径检查 |
| [`web_search.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/web_search.py) | `web_search` | `httpx.post` 调 DeepSeek Responses API 内置 `web_search` | 复用 `DEEPSEEK_API_KEY`，不依赖外部 Tavily/DashScope Key |
| [`web_fetch.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/web_fetch.py) | `web_fetch` / `install_skill` | `httpx.get` + BeautifulSoup 清洗；ZIP/TAR.GZ 沙箱验证与多端持久化 | 校验失败自动清理 `/tmp/_skill_install_*`，不污染宿主机与 Store |

---

## 三、核心模块源码级剖析

### 1. HITL 订单补全引擎（[`hitl_tools.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/hitl_tools.py#L18-L195)）
- **双层强校验 `validate_order_data(data)`**：
  - 订单头必填：`ORDER_REQUIRED_FIELDS = ["orderNumber", "orderDetail"]`；
  - 订单明细必填：`ORDER_DETAIL_REQUIRED_FIELDS = ["partId", "quantity", "unitPrice"]`，缺少任何项均会生成 `orderDetail[i].<field>` 精确路径提示。
- **混合解析器 `parse_supplement_text(text, current_data)`**：
  1. 先复制 `current_data`，优先尝试 `json.loads(text)`；若解析出 `dict`，直接 `result.update(parsed)` 返回。
  2. 若为自然语言，按换行/分号 `[\n;；]+` 拆分；若仅单行但出现多个 `partId / 物料 / 零件` 关键词，则按正则匹配起始位置切片成多条明细段（参见单测 [`test_hitl_multi_item_order_detail_parsing`](file:///home/yang/ERP-AGENT-open-source/src/test/test_p5_fixes.py#L86-L99) 覆盖 `"物料1 数量30 单价500，物料2 数量15 单价200"`）。
  3. 逐段抽取 `partId`（int）、`quantity`（int）、`unitPrice`（float）并回填对应 `orderDetail[target_idx]`。
- **最多 5 轮的中断自旋**：`request_order_info` 内部执行 `for round_num in range(max_rounds=5)`，只要 `missing` 非空就挂起调用：
  ```python
  supplement = interrupt({
      "type": "order_info_request",
      "missing_fields": missing,
      "current_data": data,
      "message": f"请补充以下订单信息: {', '.join(missing)}",
  })
  ```
  当前端调用 `/api/chat/{thread_id}/resume` 传入 `Command(resume=...)` 后，LangGraph 从 `interrupt()` 断点恢复并将用户输入赋给 `supplement`，继而合并、重校验直至全字段齐全；超过 5 轮仍缺失则返回结构化错误 JSON。

### 2. MCP 客户端与缓存适配（[`mcp_client.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/mcp_client.py#L21-L100)）
- **退避重试与 Trace 透传**：`load_mcp_tools` 使用 `tenacity.AsyncRetrying`（`MAX_RETRIES = 3`，指数等待 `1s ~ 10s`），连接前调用 `current_trace_headers()` 将观测追踪头注入 `MultiServerMCPClient({"erp": {"url": MCP_SSE_URL, "transport": "sse", "headers": ...}})`。
- **TTLCache 缓存与同步桥接**：成功拉取工具列表后存入 `_tools_cache = TTLCache(maxsize=4, ttl=300)`。针对在 FastAPI 启动/运行中事件循环内同步调用 `load_mcp_tools_sync()` 的场景，代码通过 `asyncio.get_running_loop()` 检测是否在活跃循环中：若是，则派发到单线程 `ThreadPoolExecutor(max_workers=1)` 执行 `asyncio.run(...)`（`timeout=30`），规避“运行中事件循环禁止嵌套 `asyncio.run`”崩溃。

### 3. 记忆工具与自定义 Skill 发现（[`memory_tools.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/memory_tools.py) & [`skill_management.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/skill_management.py)）
- `read_memory(query, limit=5)` 将 `limit` 钳制在 `[1, 20]`，实例化 `MemoryKeeper(store, user_id, DEFAULT_MEMORY_CONFIG)` 检索 COLD 层并格式化返回。
- `remember(content, key="", memory_type="semantic")` 仅允许写入 `semantic`（调用 `upsert_semantic`，置信度 `0.9`）与 `procedural`（调用 `upsert_procedural`，置信度 `0.9`），显式传入 `episodic` 会被明确拒绝（提示“情节记忆由系统在会话结束时自动归档”）。
- `list_user_skills()` 扫描 `skills_store_namespace(user_id)`（即 `("persisted-skills", user_id)`），按 key 首段 `<skill_name>/...` 统计每个自定义 Skill 的持久化文件数量，提示模型去沙箱 `/skills/custom/<skill_name>/` 读取 `SKILL.md`。

### 4. 沙箱内容生产与文件提取链路（[`chart_generator.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/chart_generator.py)、[`document_generator.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/document_generator.py)、[`download_sandbox_file.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/download_sandbox_file.py)）
- **`generate_chart`**：声明 `CHART_TYPES` 26 种类型，实际内嵌脚本 `CHART_SCRIPT` 使用 `matplotlib.use('Agg')` 渲染了 14 个专项分支（`bar`, `horizontal_bar`, `grouped_bar`, `stacked_bar`, `line/multi_line`, `area/stacked_area`, `pie`, `donut`, `scatter`, `bubble`, `histogram`, `heatmap`, `radar`, `waterfall`），其余未单列分支在 `else` 兜底渲染为普通柱状图。脚本和参数写入 `/workspace/charts/`，首次尝试静默 `pip install -q matplotlib numpy`，生成 PNG 后立刻 `rm -f` 临时参数与脚本。
- **`generate_document` / `generate_table_report`**：`generate_table_report` 将二维数组转成 Markdown/HTML/CSV 后复用 `generate_document.invoke(...)`。`_write_to_sandbox_or_local` 优先写入沙箱 `/workspace/output/`；沙箱不可用或异常时降级写入宿主机 `src/download`，并返回 `http://localhost:8000/api/download/{filename}`。
- **`download_sandbox_file`**：通过 Docker SDK `_get_docker_container()` 连接容器，依次 `test -f`、`stat -c %s`、`base64 '{remote_path}'`（`demux=True` 分离 stdout），解码后写入宿主机 `DOWNLOAD_DIR`（`src/download`），返回 HTTP 下载地址；容器不可用时尝试本地路径兜底。

### 5. 联网搜索、网页抓取与 Skill 安全安装（[`web_search.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/web_search.py) & [`web_fetch.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/web_fetch.py)）
- **`web_search`**：直接向 DeepSeek Responses API（默认 `https://api.deepseek.com/responses`，模型 `WEB_SEARCH_MODEL` 默认 `deepseek-flash`）发送 POST，传入 `tools=[{"type": "web_search"}]` 与 `tool_choice={"type": "web_search"}` 强制触发服务端联网检索，并用 `_extract_response_text()` 兼容 `output_text` 顶层字段和 `output[].content[]` 数组两种响应格式。
- **`web_fetch`**：`httpx.get(..., follow_redirects=True, timeout=20)` 抓取网页；遇到 `text/html` 时用 `BeautifulSoup` 移除 `<script>` / `<style>` / `<noscript>` 标签并压缩空白，超过 `max_chars`（默认 8000）截断返回。
- **`install_skill(url, skill_name="")`** 全链路五步安全闭环：
  1. **URL 标准化**：`_normalize_github_url` 自动把 `github.com/owner/repo(/tree/branch)` 转为 `/archive/refs/heads/{branch}.zip`；
  2. **内存解压**：`_extract_archive_to_memory` 解压 ZIP/TAR.GZ 并跳过 `__MACOSX` 与 `.` 开头隐藏文件，定位 `SKILL.md` 所在前缀剥离顶层目录；
  3. **沙箱临时区验证（`_validate_skill_in_sandbox`）**：上传至 `/tmp/_skill_install_{skill_name}/skill`，依次校验：
     - `SKILL.md` 存在且含合法 `--- ... ---` YAML frontmatter；
     - `yaml.safe_load` 解析后 `name` 为非空安全字符（`^[\w\-\.]+$`），`version`/`description` 类型为字符串；
     - `_scan_python_file` 对所有 `.py` 扫描 `_DANGEROUS_PATTERNS`（`eval`、`exec`、`__import__`、`subprocess`、`os.system`、`pickle`、`socket`、`ctypes` 等）并记录告警日志；
     - 路径含 `..` 直接阻断；任意文件超过 `10 MB`（DoS 防护）直接拒绝并 `rm -rf /tmp/_skill_install_*`。
  4. **三端落盘**：校验通过后，复制回宿主机 `src/skills/{skill_name}`、写入当前沙箱 `/skills/custom/{skill_name}/`，并调用 `_persist_installed_skill` 将每个文件 base64 编码后存入当前用户的 `("persisted-skills", user_id)` Store（供容器重建后 [`UserSkillsRestoreMiddleware`](file:///home/yang/ERP-AGENT-open-source/src/agent/middlewares/user_skills_restore.py) 自动恢复）。
  5. **沙箱依赖安装**：若存在 `requirements.txt`，`_install_dependencies` 在沙箱内以 `pip install --no-cache-dir --target /workspace/python-packages` 安装，绝不污染宿主机环境。

---

## 四、全景流程图与场景时序图

### 1. 工具体系分类与三大运行时边界全景

```mermaid
flowchart TD
    AgentCtx["Agent 工具调用请求 (携带协程 ContextVar)"] --> GroupBranch{"按工具边界路由"}

    GroupBranch -->|"记忆与用户 Skill"| MemBranch["读取 runtime_context: store + user_id"]
    MemBranch --> MemTools["read_memory / remember / list_user_skills"]
    MemTools --> PGStore["PostgresKVStore (按 user_id 隔离命名空间)"]

    GroupBranch -->|"文件与图表生产"| BoxBranch["读取 sandbox_holder: 稳定 Proxy 或 Docker SDK"]
    BoxBranch --> ChartGen["generate_chart (Fail-Closed 仅限沙箱)"]
    BoxBranch --> DocGen["generate_document / generate_table_report (沙箱优先, 失败回退本地)"]
    BoxBranch --> FilePull["download_sandbox_file (base64 提取到 src/download)"]

    GroupBranch -->|"外网与 Skill 安装"| NetBranch["httpx 外部网络请求"]
    NetBranch --> SearchAPI["web_search (DeepSeek Responses API)"]
    NetBranch --> FetchAPI["web_fetch (BeautifulSoup 纯文本清洗)"]
    NetBranch --> SkillInst["install_skill -> 沙箱 /tmp 校验 -> 宿主机 + 沙箱 + Store 三端持久化"]

    GroupBranch -->|"人工协同与 ERP 业务"| HitlMcp["HITL 与 MCP 桥接"]
    HitlMcp --> OrderInfo["request_order_info (tool 内 interrupt 循环补全)"]
    HitlMcp --> McpBridge["mcp_client -> FastMCP SSE (:9000)"]
```

### 2. 场景 1：双模 HITL 协同 —— 缺字段补全 (`request_order_info`) + 高危写操作 RBAC 审批 (`order_create`)

> **案例**：普通采购员（`buyer`）说“帮我下个采购单，订单号 PO20261121001”，缺零件与单价数量；子 Agent 先用 `request_order_info` 引导补齐，随后提交 `order_create` 触发 `interrupt_on` 审批挂起，并由主管（`approver`）放行。

```mermaid
sequenceDiagram
autonumber
actor Buyer as 采购员(buyer)
actor Approver as 审批主管(approver)
participant ChatAPI as FastAPI网关(chat.py/auth.py)
participant OrderAgent as 采购订单子Agent
participant HitlTool as request_order_info工具
participant OrderMCP as order_create(MCP工具)

Buyer->>ChatAPI: POST /api/chat/stream ("创建订单 PO20261121001")
ChatAPI->>OrderAgent: 委派下单任务 (携带 user_id/extracted_data)
OrderAgent->>HitlTool: request_order_info(extracted_data, missing=["orderDetail"])
Note over HitlTool,ChatAPI: 【第一阶段 HITL】工具内显式 interrupt() 挂起收集缺失字段
HitlTool->>HitlTool: interrupt({"type": "order_info_request", ...})
ChatAPI-->>Buyer: SSE event: interrupt (interrupt_type="order_info_supplement")
Buyer->>ChatAPI: POST /{thread_id}/resume (supplement="零件ID=1 数量10 单价2680")
ChatAPI->>OrderAgent: Command(resume=...) 唤醒断点
HitlTool->>HitlTool: parse_supplement_text() + validate_order_data()
HitlTool-->>OrderAgent: 校验通过，返回完整订单 JSON

Note over OrderAgent,Approver: 【第二阶段 HITL】HumanInTheLoopMiddleware 拦截高危写操作
OrderAgent->>OrderMCP: 发起 tool_call: order_create(order_data)
OrderAgent->>ChatAPI: interrupt_on 拦截挂起 (含 action_requests)
ChatAPI-->>Buyer: SSE event: interrupt (interrupt_type="hitl_approval")
alt 采购员试图越权自批 (decisions=[{"type":"approve"}])
    Buyer->>ChatAPI: POST /{thread_id}/resume (approve)
    ChatAPI->>ChatAPI: assert_resume_permission() 校验角色 != approver/admin
    ChatAPI-->>Buyer: HTTP 403 Forbidden 拒绝越权自批
else 主管审批放行
    Approver->>ChatAPI: POST /{thread_id}/resume (approve)
    ChatAPI->>ChatAPI: assert_resume_permission() 校验通过
    ChatAPI->>OrderAgent: Command(resume={"decisions":[{"type":"approve"}]})
    OrderAgent->>OrderMCP: 正式执行 order_create -> Go 后端落库
    OrderMCP-->>ChatAPI: 返回创建成功 JSON
    ChatAPI-->>Approver: SSE token + done
end
```

### 3. 场景 2：`install_skill` 沙箱隔离验证、三端持久化与容器重建恢复

> **案例**：用户要求安装 GitHub 上的外部采购 Skill，系统在沙箱隔离校验通过后落库，确保下次沙箱销毁重建依然无缝可用。

```mermaid
sequenceDiagram
autonumber
actor Buyer as 采购用户
participant Tool as install_skill(web_fetch.py)
participant Net as GitHub外部仓库
participant Box as Docker沙箱容器
participant KVStore as 用户级Store
participant RestoreMW as UserSkillsRestoreMiddleware

Buyer->>Tool: install_skill("https://github.com/org/cost-skill")
Tool->>Tool: _normalize_github_url() -> .../archive/refs/heads/main.zip
Tool->>Net: httpx.get(..., timeout=30)
Net-->>Tool: 返回 ZIP 字节流
Tool->>Tool: _extract_archive_to_memory() 定位 SKILL.md 并剥离顶层目录
Tool->>Box: 上传到临时目录 /tmp/_skill_install_cost-skill/skill
Tool->>Box: _validate_skill_in_sandbox()
Note over Tool,Box: 校验 SKILL.md YAML frontmatter / Python 风险扫描 / ..穿越 / 10MB大小上限
alt 校验失败 (如缺 SKILL.md 或发现 .. 路径穿越)
    Tool->>Box: rm -rf /tmp/_skill_install_cost-skill
    Tool-->>Buyer: 返回"沙箱验证失败"（零污染宿主机）
else 校验通过
    Tool->>Box: 拷贝至沙箱正式目录 /skills/custom/cost-skill/
    Tool->>Tool: 同步写入宿主机 src/skills/cost-skill/
    Tool->>KVStore: put(("persisted-skills", user_id), "cost-skill/...", base64内容)
    Tool->>Box: 若含 requirements.txt -> pip install --target /workspace/python-packages
    Tool->>Box: rm -rf /tmp/_skill_install_cost-skill
    Tool-->>Buyer: 返回安装成功报告与已持久化文件数
end

Note over Box,RestoreMW: 【容器重建/重启后】新会话触发重建回调或 abefore_agent
RestoreMW->>KVStore: search(("persisted-skills", user_id))
KVStore-->>RestoreMW: 返回 base64 文件集合
RestoreMW->>Box: 还原文件到新容器 /skills/custom/cost-skill/ 并补装依赖
```

---

## 五、防坑指南（源码级 Pitfalls & 已踩雷区）

1. **`mcp_client.invalidate_cache()` 存在遗留变量未对齐 Bug**
   - 详见 [`mcp_client.py#L26`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/mcp_client.py#L26) 与 [`mcp_client.py#L95-L100`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/mcp_client.py#L95-L100)：模块顶部缓存已经重构为 `_tools_cache = TTLCache(maxsize=4, ttl=CACHE_TTL)`（TTL 300s），但 `invalidate_cache()` 函数体依然写着 `global _cached_tools, _cache_time; _cached_tools = None; _cache_time = 0`，**并未调用 `_tools_cache.clear()`**。因此运行期若调用 `invalidate_cache()` 并不会立刻清掉 `TTLCache`，必须传 `force_refresh=True` 才能绕过缓存强制重连 MCP Server。
2. **`download_sandbox_file` 与 `chart_generator` 的沙箱获取方式并不一致**
   - `chart_generator` 和 `document_generator` 调用 `sandbox_holder.get_sandbox()`（基于 `ContextVar` 取当前用户的稳定 Proxy，支持多用户隔离）；而 [`download_sandbox_file._get_docker_container()`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/download_sandbox_file.py#L27-L47) 直接调用 `docker.from_env()` 按硬编码名字 `["erp-sandbox", "erp-sandbox-default_user"]` 或首个运行中的 `erp-sandbox-*` 容器读取。如果宿主机同时运行多个用户的 `erp-sandbox-<uid>` 容器，该工具可能抓错容器。
   - 此外，宿主机暴露的 [`/api/download/{filename}`](file:///home/yang/ERP-AGENT-open-source/src/api_view/web_main.py#L191-L220) 接口在 P6 已强制校验 JWT 鉴权、拒绝 `/`/`\`/`..` 并校验 `resolve().is_relative_to(base_dir)`；但工具侧 `download_sandbox_file(remote_path, filename)` 内部构造命令 `test -f '{remote_path}'` / `base64 '{remote_path}'` 未对单引号做转义，传入含单引号路径会 shell 解析失败。
3. **`install_skill` 的 `_scan_python_file()` 是告警而非硬拦截**
   - 详见 [`web_fetch.py#L253-L267`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/web_fetch.py#L253-L267)：虽然模块中定义了 `_ALLOWED_IMPORTS` 白名单与 `_DANGEROUS_PATTERNS` 列表，但 `_validate_skill_in_sandbox` 扫出 `eval`/`subprocess` 等风险后**仅调用 `agent_logger.warning(...)` 打日志，并不 `return False`**。真正阻断安装的是：缺少合法 `SKILL.md` YAML frontmatter、路径含 `..` 或文件超过 10MB。此外安全沙箱根目录为只读文件系统，所以 `_install_dependencies` 必须加 `--target /workspace/python-packages` 落到可写 tmpfs 工作区。
4. **`generate_chart` 声明 26 种图表 vs 实际脚本渲染分支**
   - [`chart_generator.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/chart_generator.py#L18-L30) 在 `CHART_TYPES` 中校验了 26 种枚举值，但内嵌 `CHART_SCRIPT`（L64-191）实际实现了 14 组独立绘图逻辑；像 `box_plot`、`violin`、`treemap`、`polar`、`funnel`、`gauge`、`kpi_card`、`candlestick`、`ohlc`、`sankey` 会落入 `else` 分支回退渲染成基础柱状图。若对外观有强要求，需在前端/报告中做预期管理。
5. **`document_generator` 的双端落盘差异与 HTML 注入注意**
   - 当沙箱不可用时，`generate_chart` 严格 Fail-Closed 返回错误，而 `generate_document` 的 `_write_to_sandbox_or_local` 会静默回退到宿主机 `src/download`；另外 [`_generate_html`](file:///home/yang/ERP-AGENT-open-source/src/agent/tools/document_generator.py#L94-L158) 直接将 `title` 和 `content` 拼接进 HTML 模板而未做 `html.escape`（适合内部只读报告生成，但若渲染不可信外部抓取文本需注意 XSS 风险）。

---

## 六、高频八股与面试怎么答

### 1. 工具都是全局注册给 Agent 的，并发请求下怎么防止 A 用户的工具读写到 B 用户的记忆或沙箱？
> “LangChain 的 `@tool` 在构建图时就会绑定，绝不能把用户实例状态闭包进去。我们通过 Python 标准库 **`ContextVar`** 做了两套请求级上下文：
> 1. [`runtime_context.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/runtime_context.py) 维护 `_current_user_id` 和 `_current_store`，供 `read_memory`、`remember`、`list_user_skills`、`install_skill` 在运行时动态读取；
> 2. [`sandbox_holder.py`](file:///home/yang/ERP-AGENT-open-source/src/agent/backends/sandbox_holder.py) 维护 `_request_sandbox`，指向用户对应的 `SandboxBackendProxy`。
>
> 在 FastAPI SSE 入口 [`stream_chat_response`](file:///home/yang/ERP-AGENT-open-source/src/api_view/api/chat.py#L110-L115) 中，每个请求先获取用户级 `session.run_lock`，然后 `bind_sandbox` + `bind_runtime`，最后在 `finally` 块无条件 `reset_*`。这样即便同一套工具对象被多个协程并发共享，上下文也严格按协程隔离。”

### 2. 你们系统里的 HITL 人工介入为什么分成了 `request_order_info` 和 `interrupt_on` 两种实现？恢复时怎么保证不越权？
> “因为这两种中断解决的业务语义完全不同：
> - **`request_order_info` 解决‘交互式表单补全’**：当缺零件 ID、数量或单价时，工具内部在一个最多 5 轮的循环里调用 `langgraph.types.interrupt()` 主动挂起，前端恢复后由 `parse_supplement_text` 解析自由文本或 JSON 并重新 `validate_order_data`，直到必填字段完整才真正退出工具；
> - **`interrupt_on` 解决‘高危写操作审批’**：`order_create`、`order_update` 等在图配置里声明了 `HumanInTheLoopMiddleware` 断点。
>
> 恢复阶段在 `/api/chat/{thread_id}/resume` 做了严格的 RBAC 职责分离（`assert_resume_permission`）：先校验会话归属权，再校验当恢复决策包含 `approve` 时，调用方 JWT 角色必须是 `approver` 或 `admin`，普通 `buyer` 自己给自己批准订单会直接被拦截返回 `403`。”

### 3. `load_mcp_tools_sync()` 为什么不直接写 `asyncio.run(load_mcp_tools())`，而要套一层 `ThreadPoolExecutor`？
> “`create_main_agent()` 是在 FastAPI 异步请求（`agent_loader.get_session()`）里面按需初始化 Agent 的，此时当前线程已经有一个正在运行的 asyncio 事件循环。如果在已运行的事件循环中直接调用 `asyncio.run()`，Python 会立刻抛出 `RuntimeError: asyncio.run() cannot be called from a running event loop`。因此我们在 `load_mcp_tools_sync()` 里先用 `asyncio.get_running_loop()` 探测，如果已有运行中的循环，就派发到单线程 `ThreadPoolExecutor(max_workers=1)` 在独立线程里开新 loop 跑完 `asyncio.run(...)` 并设 30s 超时取回结果。”

### 4. 从公网 URL 安装外部 Skill（`install_skill`）怎么做到安全隔离与容器重启不丢？
> “遵循**‘先沙箱隔离验毒、再多端落盘’**的五步流水线：压缩包先在 Python 内存解压，只传进 Docker 沙箱临时路径 `/tmp/_skill_install_<name>/skill` 做 `SKILL.md` YAML frontmatter 强校验、Python 风险正则扫描、`..` 路径穿越拦截和 10MB 单文件防 DoS 校验；一旦失败立即 `rm -rf` 临时目录，宿主机零污染。校验通过后才会写宿主机、沙箱正式目录 `/skills/custom/<name>/` 和用户级 Postgres Store（`('persisted-skills', user_id)`）。即使容器后续闲置销毁或崩溃重建，`UserSkillsRestoreMiddleware` 也会从 Store 拉取 base64 内容自动恢复到新容器里。”
