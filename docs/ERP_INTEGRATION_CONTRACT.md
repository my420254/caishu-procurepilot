# ERP MCP 适配接入指南与默认 RESTful 参考契约

## 1. 防腐层（Anti-Corruption Layer）架构原则

本系统定位为**挂在企业既有 ERP（如金蝶云苍穹/星空、用友 BIP/NC、科研院所物资系统）之前的 AI 采购副驾驶（Copilot）**：

- **甲方真实 ERP 接口为唯一事实来源（SSOT）**：真实企业交付时，永远以甲方既有 ERP 提供的真实 API 文档为准。
- **Agent 核心零改动**：`src/mcp_server/` 作为防腐适配层，负责将外部异构 ERP API 翻译为稳定的 **23 个原子 MCP 工具**。对接新 ERP 时只需修改 `src/mcp_server/http_base.py` 与 `src/mcp_server/tools/*.py` 的协议/字段映射，Agent 核心、提示词、沙箱、记忆与 23 个原子工具名无需改动。
- **内置 `erp-go` 仿真靶机**：仓库自带的 `erp-go/` 是下述《默认 RESTful 参考契约》的标准本地替身，用于在未接入甲方真实 ERP 前让开源用户与自动化测试一键跑通全链路；生产环境直接替换 `ERP_BASE_URL` 与认证配置即可接入真实 ERP。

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
| `401` | 认证失败 | 外部 ERP Token 缺失或失效 |
| `403` | 越权 / SoD 拒绝 | 例如 `createdBy == operator_id` 同人自审自批 |
| `404` | 资源不存在 | 指定 `id` 或 `partCode` / `orderNumber` 未找到 |
| `409` | 业务冲突 | 库存不足防超卖、非法状态机跃迁、编码重复 |
| `503` / `504` | 下游不可达 / 超时 | 连接拒绝或请求超时时由 `ERPHttpClient` 结构化返回 |

---

## 3. 四大域 23 个原子接口清单

### 3.1 物料域（Parts，5 个）

| MCP 工具名 | HTTP 方法与路径 | 关键入参 / 映射说明 |
| :--- | :--- | :--- |
| `part_query` | `GET /api/parts/get/:id` | 支持 `id` 或 `part_code`（按 `partCode` 精确匹配） |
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
| `supplier_query` | `GET /api/suppliers/search` | Query: `name` |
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
| `order_search_details` | `GET /api/orders/search-details` | Query: `partName`, `startDate`, `endDate` |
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
