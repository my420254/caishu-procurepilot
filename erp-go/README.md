# erp-go

MCP 已经在调 `http://localhost:8081` 的 23 个路径。这个服务按那份合同实现，FastMCP 不用改。

## 生产化核心实现（P4）

- **主数据库（PostgreSQL）**：默认连接本地 PostgreSQL（`ERP_DSN`，默认 `postgresql://postgres:123456@127.0.0.1:15432/erp?sslmode=disable`），配置连接池（`MaxOpenConns=50`、`MaxIdleConns=10`、`ConnMaxLifetime=30m`）。
- **分布式子事务屏障（DTM）**：通过标准 `github.com/dtm-labs/client/dtmcli`（`DBTypePostgres`、`bb.CallWithDB`）与 `barriers` 唯一约束实现订单防重创建与并发幂等。
- **防超卖条件更新**：出库使用原子 SQL 条件更新 `current_quantity = current_quantity - ? AND current_quantity >= ?`，杜绝并发扣负库存。
- **订单状态机**：仅允许 `0 → 1 → 2 → 3 → 4` 流转；重复提交当前状态按幂等成功返回，非法跳步返回 `400`。新建订单固定为待审核 `0`。
- **写接口鉴权**：`requireAuthForWrites` 对 `/api/*` 写接口（`POST`/`PUT`/`PATCH`/`DELETE`）校验 `Authorization: Bearer <ERP_API_TOKEN>`，缺失或错误返回 `401`。
- **有界限流**：使用 `github.com/hashicorp/golang-lru/v2/expirable`（容量 10,000、10 分钟过期淘汰）实现 IP 令牌桶限流（默认每 IP `ERP_RATE_RPS=50`，设为 `0` 可关闭），避免长时间运行后限流表内存泄漏。
- **可观测性与探针**：暴露 `/healthz`（存活）、`/readyz`（就绪，含 DB/Redis 检查）、`/metrics`（Prometheus `erp_http_requests_total` / `erp_http_request_duration_seconds`），注入 `X-Request-ID` 与 `slog` 结构化 JSON 日志，并支持 `SIGINT` / `SIGTERM` 优雅关闭。

## 运行

```bash
cd erp-go
ERP_API_TOKEN=your-secret go run ./cmd/server
```

默认监听 `:8081`。Redis（`127.0.0.1:6379`）连通时，零件详情与库存预警会缓存 15 秒；连不上则自动降级直读 PostgreSQL。

种子数据为试验台公开物料：谐波减速机、伺服电机、绝对值编码器（`LCS-25-100` 低于安全库存，预警接口会返回它）。
