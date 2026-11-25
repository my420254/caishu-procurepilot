# 01_api_view：Web 入口、HS256 鉴权与并发限流网关剖析

> **文件归属**：[`src/api_view/web_main.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/web_main.py)、[`src/api_view/auth.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py)、[`src/api_view/rate_limit.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/rate_limit.py)  
> **模块定位**：ERP-AGENT 的外部流量总闸门，负责 CORS 白名单隔离、有界 LRU 令牌桶限流、全局流式并发准入、零第三方依赖的 HS256 JWT 验签、RBAC 职责分离（SoD）以及安全文件下载与运维探针。  
> **推荐阅读顺序**：**第 1 篇**（Web 网关入口基石）

---

## 一、架构定位与选型考量

在 P6 安全与高并发加固之前，FastAPI 入口存在四个典型工程隐患：信任请求体中的明文 `user_id`、采购员可以自批自己的订单、`allow_origins=["*"]` 搭配 `allow_credentials=True`、以及 SSE 长连接缺乏全局并发上限与租户限流。当前架构在网关层确立了四项选型原则：

### 1. 为什么自研 160 行标准库 HS256 JWT，而不直接上 `PyJWT` / `python-jose`？
- **零额外依赖与可控 Fail-Closed**：[`auth.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py#L38-L115) 仅使用 Python 标准库 `base64`、`hmac`、`hashlib`、`json`、`time` 实现 HS256 签发与验签，彻底规避第三方库版本兼容与隐式算法降级风险（明确拦截 `header.get("alg") != "HS256"`）。
- **默认 Fail-Closed（故障安全关闭）**：只要未显式设置 `WEB_AUTH_REQUIRED=false`，当 `WEB_AUTH_SECRET` 为空时，[`get_current_user`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py#L117-L135)、[`verify_access_token`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py#L76-L81) 以及健康探针 [`/readyz`](file:///home/yang/ERP-AGENT-open-source/src/api_view/web_main.py#L233-L240) **一律拒绝放行并返回 `503`**，绝不允许缺配置时退化为匿名可用。
- **动态读取密钥**：`get_auth_secret()` 每次调用实时读取环境变量，方便测试隔离和密钥热轮换。

### 2. 为什么在网关层做「职责分离（SoD）」，而不是只靠前端隐藏按钮？
- ERP 采购中，普通采购员（`buyer`）发起 `order_create` / `order_update` 会触发 LangGraph `interrupt_on` 挂起等待审批。
- 如果仅在前端隐藏「批准」按钮，恶意调用方直接带着自己的 JWT 调 `POST /api/chat/{thread_id}/resume` 传入 `{"decisions": [{"type": "approve"}]}` 即可完成「自己下单自己批」。
- [`assert_resume_permission`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py#L145-L167) 在服务端强制截断：只要 `resume_data["decisions"]` 中存在 `type == "approve"`，**必须具备 `approver` 或 `admin` 角色**，否则直接 `403`；而补充字段（`request_order_info`）或拒绝操作（`reject`）仍允许会话所有者本人执行。

### 3. 为什么要在 FastAPI HTTP 中间件层做「租户令牌桶 + 全局流式并发门控」？
- Go 后端（`erp-go`）虽有单 IP 限流，但 Agent 对话的真正瓶颈是**上游 LLM 流式推理 Token 成本、Docker 沙箱容器数与事件循环内的长连接句柄**。如果等请求打进 `session.agent.astream()` 再拦截，系统资源早已耗尽。
- **双层准入**：[`WebRateLimiter`](file:///home/yang/ERP-AGENT-open-source/src/api_view/rate_limit.py#L56-L183) 先判定**全局在途流上限**（`WEB_MAX_INFLIGHT=32`，超限返回 `503`），再扣除**租户令牌桶**（`rate=0.35/s, burst=8`，超限返回 `429`）。
- **防 OOM 与零泄漏**：令牌桶底层使用 `OrderedDict` 实现有界 LRU（默认上限 `10000` 个桶），防止恶意伪造海量租户/IP 撑爆内存；对流式响应通过 `_guarded_body_iterator()` 包装 `response.body_iterator`，确保客户端中途断开（SSE Cancel）或生成器抛错时 `finally` 块必定归还并发槽位。

### 4. 后台沙箱维护任务为什么严禁调用 `health_check_all`？
- 在 [`_sandbox_maintenance`](file:///home/yang/ERP-AGENT-open-source/src/api_view/web_main.py#L62-L81) 的注释中明确强调：**后台周期任务只做 `cleanup_idle_sandboxes` 与 `ensure_warm_pool`，绝不直接调用 `sandbox_manager.health_check_all()`**。
- 原因是只有主请求链路的 `SandboxHealthMiddleware` 持有 `SandboxBackendProxy` 与 `_rehydrate_after_sandbox_rebuild` 回调；若后台线程私自重建容器，Agent 持有的 `Proxy` 和 `Skills` 缓存不会被同步热替换。

---

## 二、核心类、数据模型与常量全景

### 1. 身份与权限模型（[`auth.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py#L15-L25)）

| 符号 / 模型 | 类型 / 字段 | 说明 |
| :--- | :--- | :--- |
| `RoleType` | `Literal["buyer", "approver", "admin"]` | 系统三元角色模型；`_VALID_ROLES` 冻结集合校验非法角色 |
| `UserIdentity` | `user_id: str`, `username: str`, `role: RoleType` | 经服务端验签后注入下游路由的不可伪造身份对象 |

### 2. 限流器与 Prometheus 指标（[`rate_limit.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/rate_limit.py#L12-L91)）

```python
class WebRateLimiter:
    def __init__(...):
        self.rate_per_sec = 0.35      # WEB_TENANT_RATE_PER_SEC: 令牌每秒补充速率 (约 2.86s 补 1 个)
        self.burst = 8                # WEB_TENANT_BURST: 单租户突发容量
        self.max_inflight = 32        # WEB_MAX_INFLIGHT: 全局流式并发槽位上限
        self.max_buckets = 10000      # WEB_RATE_LIMIT_MAX_BUCKETS: 有界 LRU 桶上限
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._inflight: int = 0
        self._lock = asyncio.Lock()
        self.total_admitted: int = 0
        self.total_rejected: int = 0
        self.evicted_buckets: int = 0
```

| Prometheus 指标名 | 类型 | 标签 | 观测用途 |
| :--- | :--- | :--- | :--- |
| `erp_web_requests_total` | `Counter` | `method`, `path`, `status` | 统计 HTTP 状态码分布（含 `401`/`403`/`429`/`503`） |
| `erp_web_rate_limited_total` | `Counter` | `reason` | 区分 `global_concurrency_saturated` 与 `tenant_rate_limit_exceeded` |
| `erp_web_inflight_streams` | `Gauge` | 无 | 实时监控在途 SSE 流并发数，用于验证零槽位泄漏 |

### 3. 应用端点清单（[`web_main.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/web_main.py#L185-L251)）

| 端点 | 鉴权要求 | 核心逻辑 |
| :--- | :--- | :--- |
| `GET /api/auth/me` | `Depends(get_current_user)` | 返回服务端验签后的 `UserIdentity.model_dump()` |
| `GET /api/download/{filename}` | `Depends(get_current_user)` | 双重防路径穿越 + 符号链接逃逸校验，返回 `download/` 下文件 |
| `GET /healthz` | 无 | Liveness 探针，固定返回 `{"status": "alive"}` |
| `GET /readyz` & `GET /health` | 无 | Readiness 探针；若开启鉴权且未配 `WEB_AUTH_SECRET`，返回 **`503`** |
| `GET /metrics` | 无 | 导出 Prometheus 文本指标 |

---

## 三、关键方法与防线深度剖析

### 1. HS256 验签防线：`verify_access_token`（[`auth.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py#L76-L115)）
校验按严格顺序串联，任何环节失败即中断：
1. **密钥存在性检查**：`signing_secret` 为空直接抛 `503`（阻止未配置密钥上线）。
2. **三段式结构与 Base64Url 解码**：拆分 `header.payload.sig`（补齐 `=` padding），解析失败统一返回 `401`。
3. **算法锁死**：严格要求 `header.get("alg") == "HS256"`，防止经典 JWT `alg: none` 伪造攻击。
4. **恒定时间签名比对**：使用 `hmac.compare_digest(actual_sig, expected_sig)`，防止通过耗时差异实施旁路时序攻击。
5. **过期时间与载荷完整性**：校验 `time.time() < float(exp)`、`sub` 非空、`role in _VALID_ROLES`。

### 2. 中间件准入与流式槽位保护：`stream_admission_and_metrics_middleware`（[`web_main.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/web_main.py#L126-L173)）
- **作用域过滤**：`_is_rate_limited_stream_path` 仅对 `POST /api/chat/stream` 和 `POST /api/chat/{thread_id}/resume` 生效，历史查询与健康探针不受流式并发槽位阻塞。
- **限流 Key 提取策略**（`_extract_rate_limit_key`）：
  - 若开启鉴权且请求头携带合法 JWT，提取 `user:{identity.user_id}` 作为租户隔离 Key（不同用户互不影响）；
  - 若缺少 Token 或验签失败，退化为 `ip:{client_host}`，确保**未登录的恶意洪泛攻击在进入路由之前就被 IP 令牌桶拦截**。
- **异常安全归还槽位**：
  - 若 `call_next(request)` 抛异常，在 `except BaseException:` 中立即 `await web_rate_limiter.release()` 并重抛；
  - 若返回带 `body_iterator` 的 `StreamingResponse`，用 `_guarded_body_iterator()` 包装并在 `finally` 中 `release()`；
  - 若下游直接返回普通 JSON 错误（如 `401`/`403`/`422` 无 `body_iterator`），立即 `release()`。

### 3. 安全文件下载双防线：`download_file`（[`web_main.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/web_main.py#L191-L220)）
1. **词法层拦截（`400`）**：拒绝空文件名、包含 `/`、`\`、`..` 或 `Path(filename).name != filename` 的输入。
2. **物理路径归属校验（`403`）**：将 `DOWNLOAD_DIR` 与目标文件同时 `.resolve()` 消除软链接，校验 `resolved_target.is_relative_to(base_dir)`，彻底阻断软链接逃逸与编码穿越。

---

## 四、核心流程 Mermaid 流程图与时序图

### 1. 网关请求准入与 RBAC 决策流程图

```mermaid
flowchart TD
    ReqIn["收到 HTTP 请求"] --> IsStream{"是否 POST /stream 或 /resume?"}
    IsStream -->|"否 (GET历史/下载/探针)"| PassThrough["直接透传至路由层 + 记录请求计数"]
    IsStream -->|"是"| ExtractKey["提取限流 Key (_extract_rate_limit_key)"]

    ExtractKey --> AuthOn{"WEB_AUTH_REQUIRED 开启?"}
    AuthOn -->|"否"| DefaultKey["Key = user:default_user"]
    AuthOn -->|"是"| ParseBearer{"Bearer JWT 验签成功?"}
    ParseBearer -->|"是"| UserKey["Key = user:{identity.user_id}"]
    ParseBearer -->|"否"| IpKey["Key = ip:{client_host}"]

    DefaultKey --> CheckInflight
    UserKey --> CheckInflight
    IpKey --> CheckInflight

    CheckInflight{"WebRateLimiter.acquire()<br/>inflight >= max_inflight(32)?"}
    CheckInflight -->|"是 (全局饱和)"| Reject503["返回 503 + 计入 global_concurrency_saturated"]
    CheckInflight -->|"否"| CheckBucket{"LRU 令牌桶扣减 >= 1.0?"}
    CheckBucket -->|"否 (超出 burst/rate)"| Reject429["返回 429 + 计入 tenant_rate_limit_exceeded"]
    CheckBucket -->|"是"| AdmitReq["inflight += 1, 放行请求"]

    AdmitReq --> DepAuth["Depends(get_current_user)"]
    DepAuth --> SecretOk{"已配置 WEB_AUTH_SECRET?"}
    SecretOk -->|"否"| Fail503["返回 503 (Fail-Closed) + release()"]
    SecretOk -->|"是"| TokenValid{"Bearer JWT 合法且未过期?"}
    TokenValid -->|"否"| Fail401["返回 401 + release()"]
    TokenValid -->|"是"| IsResume{"是否 /resume 审批恢复?"}

    IsResume -->|"否"| RunHandler["执行 SSE 流式响应"]
    IsResume -->|"是"| HasApprove{"decisions 含 approve?"}
    HasApprove -->|"是且 role 为 buyer"| Fail403["返回 403 (SoD拦截自批) + release()"]
    HasApprove -->|"否或 role 为 approver/admin"| RunHandler

    RunHandler --> WrapIter["包装 body_iterator"]
    WrapIter --> ReleaseSlot["流结束或异常断连 finally: release() 归还槽位"]
```

### 2. 全链路网关准入、SSE 槽位保护与 SoD 拦截时序图

```mermaid
sequenceDiagram
autonumber
actor Buyer as "采购员客户端"
actor Attacker as "高频/越权请求方"
participant CorsMw as "CORSMiddleware"
participant LimitMw as "限流准入中间件"
participant Limiter as "WebRateLimiter"
participant AuthDep as "Auth鉴权与SoD"
participant ChatEp as "Chat/Resume路由"

Note over Buyer,ChatEp: 场景 A：合法采购员发起 SSE 对话及客户端提前断开
Buyer->>CorsMw: POST /api/chat/stream (Origin白名单 + Bearer JWT)
CorsMw->>LimitMw: 校验 Origin 通过，转发请求
LimitMw->>AuthDep: _extract_rate_limit_key() 预解析 JWT
AuthDep-->>LimitMw: 返回 user:buyer_01
LimitMw->>Limiter: acquire("user:buyer_01")
Limiter-->>LimitMw: admitted=True (inflight=1, 扣除1令牌)
LimitMw->>AuthDep: Depends(get_current_user)
AuthDep-->>LimitMw: UserIdentity(user_id="buyer_01", role="buyer")
LimitMw->>ChatEp: 进入 chat_stream()
ChatEp-->>LimitMw: 返回 StreamingResponse(body_iterator)
LimitMw-->>Buyer: 包装 _guarded_body_iterator() 并开始推送 SSE
Note over Buyer,LimitMw: 假设客户端中途关闭网页，触发 GeneratorExit / CancelledError
LimitMw->>Limiter: finally 块执行 release() (inflight 归零，零槽位泄漏)

Note over Attacker,ChatEp: 场景 B：普通采购员试图自批订单 (SoD 拦截)
Attacker->>CorsMw: POST /api/chat/{tid}/resume (role="buyer", decisions=[approve])
CorsMw->>LimitMw: 转发请求
LimitMw->>Limiter: acquire("user:buyer_01")
Limiter-->>LimitMw: admitted=True (inflight=1)
LimitMw->>AuthDep: get_current_user() -> buyer_01 (role="buyer")
LimitMw->>ChatEp: 进入 chat_resume()
ChatEp->>AuthDep: assert_resume_permission(user, owner, resume_data)
AuthDep-->>ChatEp: 抛出 HTTPException(403, "普通采购员不可自行批准订单")
ChatEp-->>LimitMw: 返回 403 JSON 响应 (无 body_iterator)
LimitMw->>Limiter: 立即调用 release() 归还并发槽位
LimitMw-->>Attacker: HTTP 403 Forbidden
```

---

## 五、防坑指南与面试高频八股

### 防坑指南
1. **流式中间件里绝对不能在 `call_next` 返回后立即 `release()`**：FastAPI 返回 `StreamingResponse` 时，视图函数只是构建了生成器，真正的字节流尚未发送；必须在 `response.body_iterator` 迭代完全结束（或客户端断连触发 `finally`）时才 `release()`，否则并发上限保护会形同虚设。
2. **`WEB_CORS_ORIGINS` 不要配置 `*`**：`_load_cors_origins()` 会主动剔除 `*`，因为浏览器规范禁止 `Access-Control-Allow-Origin: *` 与 `Access-Control-Allow-Credentials: true` 同时出现。
3. **测试隔离时注意重置全局 `web_rate_limiter`**：`rate_limit.py` 暴露了模块级单例 `web_rate_limiter`，单测/压测切换参数时需调用 `web_rate_limiter.reset(...)` 重置 `_buckets` 与 `_inflight`。
4. **`_sandbox_maintenance` 的职责边界**：千万不要在后台协程中调用 `sandbox_manager.health_check_all()`，否则新容器建出来了，但 `AgentSession` 里引用的 `SandboxBackendProxy` 仍指向旧容器 ID。

### 面试高频八股

1. **Q：你们的 JWT 鉴权为什么不引入 `PyJWT`？如何防止常见 JWT 漏洞？**
   - **答**：本项目场景只需对称签名（HS256），用 Python 标准库 `hmac + hashlib + base64` 在 ~80 行内即可实现完整签发与验签，避免三方库升级引入的隐式风险。防漏洞重点有四条：① 强制校验 `header["alg"] == "HS256"` 杜绝 `alg: none` 攻击；② 用 `hmac.compare_digest` 防止签名时序侧信道；③ 强制检查 `exp` 与合法角色枚举；④ 默认 **Fail-Closed**，未配置 `WEB_AUTH_SECRET` 时直接返回 `503`（连 `/readyz` 也返回 `503`），避免密匙漏配变成裸奔。

2. **Q：在异步 Web 网关里如何实现单机有界限流和全局并发保护，同时避免内存泄漏？**
   - **答**：采用 `WebRateLimiter`，通过 `asyncio.Lock` 串行化共享状态修改。先校验 `_inflight < max_inflight`（默认 32，超限返回 `503` 快速泄洪），再查 `OrderedDict` 令牌桶（默认速率 `0.35/s`、突发 `8`、超限返回 `429`）。之所以用 `OrderedDict`，是因为当租户/IP 桶数达到 `max_buckets=10000` 时会调用 `popitem(last=False)` 淘汰最久未使用的桶，将内存严格控制在 O(10000) 上界；命中时 `move_to_end` 并按 `time.monotonic()` 惰性补水，不需要后台定时器。

3. **Q：你们的 SoD（职责分离）是怎么落地的？为什么不仅靠 LangGraph 的 `interrupt_on`？**
   - **答**：LangGraph 的 `interrupt_on` 解决的是「暂停图执行等待人工输入」，它本身不知道恢复请求是谁发的。我们在网关层 [`assert_resume_permission`](file:///home/yang/ERP-AGENT-open-source/src/api_view/auth.py#L145-L167) 解析服务端验签后的 `UserIdentity.role`，若恢复载荷的 `decisions` 包含 `approve`，强制要求 `role in {"approver", "admin"}`；普通 `buyer` 即使拿到了自己会话的 `thread_id` 也无法自批订单（返回 `403`）。同时 `/api/chat/stream` 彻底忽略请求体传入的 `user_id`，所有写库与沙箱路由均以 JWT 中的 `sub` 为准。
