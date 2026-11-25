# 07_erp_go：Go 采购核心微服务、DTM 事务屏障、原子扣减与旁路缓存

> **文件归属**：[`erp-go/cmd/server/main.go`](file:///home/yang/ERP-AGENT-open-source/erp-go/cmd/server/main.go)、[`internal/httpapi/router.go`](file:///home/yang/ERP-AGENT-open-source/erp-go/internal/httpapi/router.go)、[`internal/erp/model.go`](file:///home/yang/ERP-AGENT-open-source/erp-go/internal/erp/model.go)、[`store.go`](file:///home/yang/ERP-AGENT-open-source/erp-go/internal/erp/store.go)、[`barrier.go`](file:///home/yang/ERP-AGENT-open-source/erp-go/internal/erp/barrier.go)、[`command.go`](file:///home/yang/ERP-AGENT-open-source/erp-go/internal/erp/command.go)、[`seed.go`](file:///home/yang/ERP-AGENT-open-source/erp-go/internal/erp/seed.go)、[`internal/cache/cache.go`](file:///home/yang/ERP-AGENT-open-source/erp-go/internal/cache/cache.go)  
> **模块定位**：承担企业级采购台账与库存强一致交易核心，监听 `:8081`。使用 Gin + GORM + PostgreSQL + `dtmcli.BranchBarrier` + Redis 15s 旁路缓存构建高并发、零超卖、防重放与零数据竞态的交易服务。

---

## 一、五层架构职责与核心机制总览

1. **入口与优雅生命周期（`cmd/server/main.go`）**：
   - 初始化 JSON 格式 `slog` 日志；验证打开 PostgreSQL 连接池（`MaxOpenConns=50`, `MaxIdleConns=10`, `ConnMaxLifetime=30m`）；按顺序执行 `Migrate()` + 幂等机器人备件 `Seed()`；以 **300ms** 快速探测可选 Redis 缓存；装配超时完备的 `http.Server`（`ReadHeaderTimeout=5s`、`ReadTimeout=15s`、`WriteTimeout=30s`、`IdleTimeout=60s`），并在收到 `SIGINT/SIGTERM` 后预留 **10 秒**排空在途交易才退场。
2. **HTTP 接入护栏（`internal/httpapi/router.go`）**：
   - **全链路追踪**：解析并严格校验证书安全字符的 `X-Trace-Id` / W3C `traceparent` / `X-Request-ID`，无有效值时生成 UUIDv7；
   - **写接口 Bearer 鉴权 (`requireAuthForWrites`)**：若配置 `ERP_API_TOKEN`，所有 `POST`/`PUT`/`PATCH`/`DELETE` 写操作必须通过恒定时间比较 `subtle.ConstantTimeCompare`；
   - **有界 LRU IP 写限流 (`limitWrite`)**：采用 `hashicorp/golang-lru/v2/expirable`（容量 `10000`，闲置过期 `10m`）为每个客户端 IP 绑定 `rate.Limiter`，防无限 map 内存泄漏；
   - **探针与 Prometheus 指标**：`/healthz`（存活）、`/readyz`（探 PG + Redis 就绪）、`/metrics`（暴露 `erp_http_requests_total` 与延迟直方图）。
3. **PostgreSQL + `dtmcli` 子事务屏障与竞态治理（`barrier.go` & `store.go`）**：
   - **消除 `DATA RACE`**：在 `barrier.go` 的 `func init()` 一次性调用 `dtmcli.SetBarrierTableName("barriers")` 和 `dtmcli.SetCurrentDBType(dtmcli.DBTypePostgres)`，根治并发期无锁修改三方库全局变量的数据竞态；
   - **命名唯一约束升格 (`store.go`)**：`Migrate()` 使用匿名 `DO $$` 脚本将 `uniq_barrier` 唯一索引转换为表级命名约束 `ADD CONSTRAINT uniq_barrier UNIQUE USING INDEX uniq_barrier`，完美适配 PostgreSQL `ON CONFLICT ON CONSTRAINT uniq_barrier DO NOTHING`。
4. **领域交易控制与防超卖（`command.go`）**：
   - **订单创建防重 (`CreateOrder`)**：使用 `"saga"` 分支 + `gid = OrderNumber` 进入 `Call()`，先经整型分 (`cents(...)`) 核对明细金额与 `totalAmount`；重放请求自动识别 `errors.Is(err, dtmcli.ErrDuplicated) || (err == nil && !executed)` 返幂等视图 `idempotent=true`；
   - **单步线性状态机 (`UpdateOrderStatus`)**：`0 待审核 -> 1 已审核 -> 2 已发货 -> 3 已收货 -> 4 已完成`，基于 `Where("id = ? AND status = ?", id, o.Status)` CAS 推进；
   - **原子条件更新防超卖 (`ChangeStock`)**：入出库若附带 `requestID` 则走 `gid = "stock:" + requestID` 屏障去重；出库 SQL 采用 `UPDATE inventories SET current_quantity = current_quantity - ? WHERE part_id = ? AND current_quantity >= ?` 检查 `RowsAffected == 1`，杜绝并发负库存。
5. **优雅降级旁路缓存（`internal/cache/cache.go`）**：
   - 对高频只读查询（零件/库存预警）提供 15 秒短 TTL JSON 缓存，创建或出入库变更时主动 `Del(...)`；Redis 未配置或断连时自动退化为直读 PG 零阻塞。

---

## 二、Go 交易防重与库存原子扣减时序图

```mermaid
sequenceDiagram
    autonumber
    participant ClientReq as MCP Server / HTTP调用方
    participant RouterMW as Gin中间件(Trace/Bearer/LRU限流)
    participant CmdSvc as erp.Service (command.go)
    participant BarrierMod as erp.Call (barrier.go)
    participant PGConn as PostgreSQL(:15432/erp)
    participant RedisOpt as internal/cache(15s TTL)

    ClientReq->>RouterMW: POST /api/inventory/outbound (Bearer + requestId)
    RouterMW->>RouterMW: 校验 X-Trace-Id -> 恒定时间比对 Token -> 检查 IP expirable.LRU
    RouterMW->>CmdSvc: ChangeStock(partID, -need, requestID)
    CmdSvc->>BarrierMod: Call(db, "saga", "stock:"+requestID, "01", "action", apply)
    BarrierMod->>PGConn: BEGIN TX + INSERT INTO barriers ... ON CONFLICT ON CONSTRAINT uniq_barrier DO NOTHING
    alt 重复 requestID (executed == false)
        PGConn-->>BarrierMod: 冲突影响 0 行，跳过 apply 回调
        BarrierMod-->>CmdSvc: 返回 errDuplicate (转换为幂等读取当前最新库存)
    else 首次执行
        BarrierMod->>PGConn: 执行 SELECT 查台账 + 执行:<br/>UPDATE inventories SET current_quantity=current_quantity-need WHERE part_id=? AND current_quantity>=need
        alt RowsAffected == 0 (并发抢空)
            PGConn->>PGConn: ROLLBACK (含 barriers 记录一并回滚!)
            PGConn-->>ClientReq: 返回业务码 409 (insufficient stock)
        else 扣减成功 (RowsAffected == 1)
            PGConn->>PGConn: COMMIT 原子提交屏障与库存变化
            CmdSvc->>RedisOpt: Del 失效预警与零件列表缓存
            CmdSvc-->>ClientReq: 返回最新库存 JSON (200 OK)
        end
    end
```

---

## 三、数据实体模型核心约定 (`model.go` & `seed.go`)

* **演示目录与真实试验台备件 1:1 对齐 (`seed.go`)**：内置绿的谐波减速机（`CSF-17-80` 等）、汇川伺服电机（`MS1H1-40B`）、多摩川编码器（`TS5700N8501`）与供应商关系（幂等写入不污染用户改动数据）；
* **全表金额防浮误差**：尽管数据库存为价格数值，`validateOrderDetails` 在校验 `totalAmount` 前全部转为整型“分（`cents`）”做精确算术校对。

---

## 四、常见陷阱与面试提问点

- **陷阱 1（`dtmcli` 静默返回 `nil`）**：`BranchBarrier` 在 `"saga"`/`"action"` 模式下遭遇唯一键冲突不会像 `"msg"` 那样直接吐出 `dtmcli.ErrDuplicated`，而是悄悄跳过 `busiCall` 直接返回 `nil`！必须像 [`barrier.go:80-95`](file:///home/yang/ERP-AGENT-open-source/erp-go/internal/erp/barrier.go#L80-L95) 那样配合 `executed` 布尔标记识别重放。
- **陷阱 2（`go test -race` 数据竞态）**：三方库的包级全局 setter（如 `dtmcli.SetCurrentDBType`）绝不能出现在 HTTP 请求处理路径中，必须放进 `init()` 单线程期执行。
- **高频面试题**：为什么限流器选择了 `expirable.LRU(10000, nil, 10*time.Minute)` 而不是 `sync.Map`？（`sync.Map` 虽然并发安全，但没有容量封顶和过期淘汰机制；面对海量随机扫 IP 请求会导致内存只增不减直至 OOM，而 `expirable.LRU` 内建锁安全与双维淘汰策略。）
