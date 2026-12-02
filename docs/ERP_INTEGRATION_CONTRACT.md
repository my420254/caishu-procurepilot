# 采枢（CaiShu）外部 ERP 防腐层接入指南与默认契约

## 1. 防腐层（Anti-Corruption Layer）架构原则

**采枢（CaiShu）**定位为**外挂在公司既有 ERP（如金蝶云星空、用友 BIP/NC、院所物资系统）前面的智能采购协同工作台**：

- **甲方真实 ERP 接口为唯一事实来源（SSOT）**：真实企业交付时，永远以甲方既有 ERP 提供的真实 API 与统一身份认证（SSO）文档为准。
- **采枢核心零改动**：`src/mcp_server/` 作为防腐适配层，通过官方单端点 **`Streamable HTTP`（`POST /mcp` + `GET /healthz`）** 将外部异构 ERP API 翻译为稳定的 **23 个原子 MCP 工具**（大模型的工具 Schema 中严禁暴露 `created_by`、`operator_id`、`request_id` 等系统字段，全部由 `mcp_client` 原生拦截器与 `get_http_headers()` 通过 HTTP 请求头隐式透传）；FastAPI `/api/auth/login` 通过 HTTP 对接外部 ERP 认证服务并签发内部会话 JWT，**绝不在 SQL 层跨 Schema 直查外部 ERP 数据库**。
- **内置 `erp-go` 金蝶契约仿真靶机**：仓库自带的 `erp-go/`（独占 `erp_sim` Schema）仅仅是模拟金蝶/用友外部 ERP 23 个业务接口与员工认证接口的标准本地替身，用于未接入甲方真实系统前的一键演示与自动化真链路回归，**绝非重造 ERP**。

---

## 2. 默认 RESTful 参考契约

### 2.1 连接与认证环境变量

| 变量名 | 默认值 / 示例 | 说明 |
| :--- | :--- | :--- |
| `ERP_BASE_URL` | `http://127.0.0.1:8081` | 外部 ERP 网关基地址 |
| `ERP_API_TOKEN` | `""` | 可选，自动注入 `Authorization: Bearer <token>` |
| `ERP_AUTH_HEADER` | `""` | 可选自定义认证头（如 `X-Kingdee-Token: abc`） |
| `HTTP_TIMEOUT` | `30.0` | 单次请求超时秒数（超时返回结构化 `504`） |

### 2.2 标准出站请求头

`ERPHttpClient`（`src/mcp_server/http_base.py`）对所有出站请求自动透传：
- `X-Trace-Id` / `traceparent`：全链路追踪标识（与 Langfuse Trace 及 `erp-go` 日志贯通）；
- `X-Idempotency-Key`：写操作幂等键（由 `WriteIdempotencyMiddleware` 注入稳定 `tool_call_id`）；
- `X-User-Id`：经服务端 JWT 验签的操作人 `user_id`（用于 `order_create` 记录 `createdBy` 与 `order_update_status` 执行 SoD 防自审自批校验）。

### 2.3 统一响应信封与错误码

```json
{"code":200,"message":"success","data":{...}}
```

| 业务状态码 | 含义 | 说明 |
| :--- | :--- | :--- |
| `200` | 成功 | 返回紧凑 JSON（无 `indent=2` 缩进） |
| `400` | 参数校验失败 | 强类型 Pydantic 拦截或 ERP 参数错误 |
| `401` | 认证失败 | 外部 ERP 账密/Token 缺失或失效（登录端点同时返回 HTTP `401`） |
| `403` | 越权 / SoD 拒绝 | 例如 `createdBy == operator_id` 同人自审自批，或停用账号 |
| `404` | 资源不存在 | 指定 `id` 或 `partCode` / `orderNumber` 未找到 |
| `409` | 业务冲突 | 库存不足防超卖、非法状态机跃迁、编码重复 |
| `503` / `504` | 下游不可达 / 超时 | 连接拒绝或请求超时时由 `ERPHttpClient` 结构化返回 |

### 2.4 员工身份认证契约（SSO / 登录换票）

- **接口**：`POST /api/auth/login`
- **入参**：`{"username": "buyer_zhang", "password": "***"}`
- **成功响应（HTTP `200`）**：`{"code": 200, "message": "success", "data": {"userId": "buyer_zhang", "username": "张敏（采购员）", "role": "buyer"}}`
- **失败响应**：错密返回 HTTP `401`（`code=401`），停用账号返回 HTTP `403`（`code=403`）。采枢 FastAPI 接入层同时校验 HTTP 状态码与业务 `code == 200`（Fail-Closed），通过后签发内部 HS256 Bearer JWT 实现角色权限继承。

---

## 3. 四大域 23 个原子接口清单

### 3.1 物料域（Parts，5 个）

| MCP 工具名 | HTTP 方法与路径 | 关键入参 / 映射说明 |
| :--- | :--- | :--- |
| `part_get` | `GET /api/parts/get/:id` | 支持 `id` 或 `part_code`（按 `partCode` 精确匹配） |
| `part_search` | `GET /api/parts/search` | Query: `name` |
| `part_by_supplier` | `GET /api/parts/supplier/:supplierId` | Path: `supplierId` |
| `part_page` | `GET /api/parts/page` | Query: `current`, `size`, `name`, `category`, `supplierId` |
| `part_create` | `POST /api/parts/create` | JSON: `partCode`, `name`, `purchasePrice`, 等 |

### 3.2 库存域（Inventory，6 个）

| MCP 工具名 | HTTP 方法与路径 | 关键入参 / 映射说明 |
| :--- | :--- | :--- |
| `inventory_warning` | `GET /api/inventory/warning` | 无参数，返回 `currentQuantity < safetyStock` 列表 |
| `inventory_page` | `GET /api/inventory/page` | Query: `current`, `size`, `partName`, `warehouseLocation` |
| `inventory_check` | `GET /api/inventory/check` | 无参数，返回总 SKU、预警数与库存总值 |
| `inventory_inbound` | `POST /api/inventory/inbound` | Query: `partId`, `quantity`, `warehouseLocation`, `requestId` + `X-Idempotency-Key` |
| `inventory_outbound` | `POST /api/inventory/outbound` | Query: `partId`, `quantity`, `requestId` + `X-Idempotency-Key` |
| `inventory_get` | `GET /api/inventory/get/:id` | Path: `id` |

### 3.3 供应商域（Suppliers，5 个）

| MCP 工具名 | HTTP 方法与路径 | 关键入参 / 映射说明 |
| :--- | :--- | :--- |
| `supplier_search` | `GET /api/suppliers/search` | Query: `name` |
| `supplier_page` | `GET /api/suppliers/page` | Query: `current`, `size`, `name`, `status`, `creditRating` |
| `supplier_get` | `GET /api/suppliers/get/:id` | Path: `id` |
| `supplier_create` | `POST /api/suppliers/create` | JSON: `supplierCode`, `name`, `creditRating`, `status`, 等 |
| `supplier_update_status` | `PATCH /api/suppliers/update-status/:id` | Path: `id`, Query: `status` (`0`/`1`) |

### 3.4 采购订单域（Orders，7 个）

| MCP 工具名 | HTTP 方法与路径 | 关键入参 / 映射说明 |
| :--- | :--- | :--- |
| `order_create` | `POST /api/orders/create` | 强类型 Pydantic 入参映射为 `orderNumber`, `totalAmount`, `status`, `createdBy`, `remark`, `orderDetail[]`；透传 `X-Idempotency-Key` 与 `X-User-Id` |
| `order_update` | `PUT /api/orders/update/:id` | 强类型 Pydantic 入参映射为 `totalAmount`, `remark`, `orderDetail[]` |
| `order_page` | `GET /api/orders/page` | Query: `current`, `size`, `orderNumber`, `status`, `startDate`, `endDate` |
| `order_get` | `GET /api/orders/get/:id` | 支持 `id` 或 `order_number`（按 `orderNumber` 精确匹配） |
| `order_search` | `GET /api/orders/search-details` | Query: `partName`, `startDate`, `endDate` |
| `order_statistics` | `GET /api/orders/statistics` | Query: `startDate`, `endDate` |
| `order_update_status` | `PATCH /api/orders/update-status/:id` | Path: `id`, Query: `status` (`0..4`), Header: `X-User-Id`（SoD 防自批） |

---

## 4. 真实 ERP（金蝶 / 用友 / 院所系统）适配对照清单

对接真实商业/自研 ERP 时，只需在 `src/mcp_server/` 完成两步映射：

1. **认证头适配（`src/mcp_server/http_base.py`）**：
   - 若外部 ERP 使用 OAuth2 / 网关静态 Token，直接配置 `ERP_API_TOKEN` 或 `ERP_AUTH_HEADER`；
   - 若需动态换票（如金蝶 `K3Cloud` 登录 Cookie / 用友 `access_token`），在 `_build_headers()` 中接入令牌缓存刷新逻辑。
2. **字段与路径翻译（`src/mcp_server/tools/*.py`）**：

| 原子概念 | 本契约字段 | 金蝶云星空常见映射 | 用友 BIP / NC 常见映射 |
| :--- | :--- | :--- | :--- |
| 物料编码 | `partCode` | `FNumber` | `material_code` |
| 订单编号 | `orderNumber` | `FBillNo` | `vbillcode` |
| 订单明细 | `orderDetail[]` | `FPOOrderEntry[]` | `body[]` (`pk_material`, `nnum`, `nqtorigprice`) |
| 幂等透传键 | `X-Idempotency-Key` | 请求扩展头 / `FThirdBillNo` | `requestId` / 幂等流水号 |
