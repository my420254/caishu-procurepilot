// Package httpapi 实现 erp-go 的 HTTP 路由编排与接入层防护体系。
//
// 【架构定位】
// 面向内部 FastMCP 网关与管理终端暴露 23 个供应链 REST 接口，以及运维健康探针与 Prometheus 指标端点：
//  1. 可观测追踪（requestObservability）：校验并透传 W3C traceparent / X-Trace-Id，记录结构化 slog 与接口耗时/状态指标；
//  2. 写接口鉴权（requireAuthForWrites）：使用 subtle.ConstantTimeCompare 执行 Bearer 令牌校验防止计时攻击；
//  3. 有界写限流（limitWrite）：基于 expirable.LRU 按 IP 维持有界令牌桶（上限 10000 桶、闲置 10 分钟淘汰），防止无限 map 泄漏；
//  4. 探针分离：/healthz 仅汇报进程存活，/readyz 与 /health 同时探测 PostgreSQL 与 Redis 连通性。
package httpapi

import (
	"context"
	"crypto/subtle"
	"log/slog"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"erp-go/internal/cache"
	"erp-go/internal/erp"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/hashicorp/golang-lru/v2/expirable"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"golang.org/x/time/rate"
)

var (
	// erpHTTPRequestsTotal 统计按请求方法、匹配路由模板与 HTTP 状态码维度划分的请求总次数。
	erpHTTPRequestsTotal = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "erp_http_requests_total",
			Help: "erp-go 处理的 HTTP 请求累计次数。",
		},
		[]string{"method", "path", "status"},
	)
	// erpHTTPDurationSeconds 记录各 HTTP 路由端点的响应耗时分布（秒）。
	erpHTTPDurationSeconds = prometheus.NewHistogramVec(
		prometheus.HistogramOpts{
			Name:    "erp_http_request_duration_seconds",
			Help:    "erp-go HTTP 请求处理延迟分布（秒）。",
			Buckets: prometheus.DefBuckets,
		},
		[]string{"method", "path"},
	)
)

func init() {
	// 启动期注册全量指标，保证 /metrics 即使尚无请求也能立即输出完整指标结构。
	prometheus.MustRegister(erpHTTPRequestsTotal, erpHTTPDurationSeconds)
}

// API 聚合路由依赖：领域核心服务、可选 Redis 旁路缓存、IP 写限流器与写鉴权令牌。
type API struct {
	svc      *erp.Service
	cache    *cache.Cache
	limit    *gate
	apiToken string
}

// gate 基于有界淘汰 LRU 缓存保存按客户端 IP 隔离的令牌桶限流器。
type gate struct {
	rps   rate.Limit
	burst int
	m     *expirable.LRU[string, *rate.Limiter]
}

// New 使用环境变量 ERP_API_TOKEN 初始化 Gin 路由引擎。
func New(svc *erp.Service, c *cache.Cache, rps float64) *gin.Engine {
	return NewWithAuth(svc, c, rps, os.Getenv("ERP_API_TOKEN"))
}

// NewWithAuth 显式装配鉴权令牌、旁路缓存与 IP 限流器，注册运维端点及全量 /api 供应链路由。
func NewWithAuth(svc *erp.Service, c *cache.Cache, rps float64, apiToken string) *gin.Engine {
	if c == nil {
		c = &cache.Cache{}
	}
	api := &API{svc: svc, cache: c, apiToken: strings.TrimSpace(apiToken)}
	if rps > 0 {
		burst := int(rps * 2)
		if burst < 1 {
			burst = 1
		}
		api.limit = &gate{
			rps:   rate.Limit(rps),
			burst: burst,
			// 上限 10000 个 IP 桶且 10 分钟无流量自动清理，兼顾抗突发刷流与有界内存。
			m:     expirable.NewLRU[string, *rate.Limiter](10000, nil, 10*time.Minute),
		}
	}
	r := gin.New()
	r.Use(gin.Recovery(), requestObservability())
	r.GET("/healthz", func(c *gin.Context) { ok(c, gin.H{"status": "alive"}) })
	r.GET("/readyz", api.readiness)
	r.GET("/health", api.readiness)
	r.GET("/metrics", gin.WrapH(promhttp.Handler()))
	r.POST("/api/auth/login", api.requireAPIAuth, api.limitWrite, api.authLogin)

	// /api 分组挂载全业务接口 Bearer 鉴权（读写统一零信任门禁）与按 IP 写限流双重防护中间件（共 23 个业务接口）。
	g := r.Group("/api")
	g.Use(api.requireAPIAuth, api.limitWrite)
	g.GET("/parts/get/:id", api.partGet)
	g.GET("/parts/search", api.partSearch)
	g.GET("/parts/supplier/:id", api.partBySupplier)
	g.GET("/parts/page", api.partPage)
	g.POST("/parts/create", api.partCreate)
	g.GET("/suppliers/search", api.supplierSearch)
	g.GET("/suppliers/page", api.supplierPage)
	g.GET("/suppliers/get/:id", api.supplierGet)
	g.POST("/suppliers/create", api.supplierCreate)
	g.PATCH("/suppliers/update-status/:id", api.supplierStatus)
	g.POST("/orders/create", api.orderCreate)
	g.PUT("/orders/update/:id", api.orderUpdate)
	g.GET("/orders/page", api.orderPage)
	g.GET("/orders/get/:id", api.orderGet)
	g.GET("/orders/search-details", api.orderDetails)
	g.GET("/orders/statistics", api.orderStats)
	g.PATCH("/orders/update-status/:id", api.orderStatus)
	g.GET("/inventory/warning", api.invWarning)
	g.GET("/inventory/page", api.invPage)
	g.GET("/inventory/check", api.invCheck)
	g.POST("/inventory/inbound", api.inbound)
	g.POST("/inventory/outbound", api.outbound)
	g.GET("/inventory/get/:id", api.invGet)
	return r
}

type traceCtxKey struct{}

// TraceIDFromContext 从当前请求 Context 提取由 requestObservability 校验并绑定的链路 Trace ID。
func TraceIDFromContext(ctx context.Context) string {
	if v, ok := ctx.Value(traceCtxKey{}).(string); ok {
		return v
	}
	return ""
}

// isSafeTraceToken 检查透传的 Trace ID 是否仅由可见 ASCII 安全字符组成且长度在 1~64 之间，防范日志注入攻击。
func isSafeTraceToken(s string) bool {
	if len(s) == 0 || len(s) > 64 {
		return false
	}
	for i := 0; i < len(s); i++ {
		if s[i] < 0x21 || s[i] > 0x7e {
			return false
		}
	}
	return true
}

// parseW3CTraceparent 解析标准 W3C traceparent 头并抽取非全零的 32 位十六进制 TraceID。
func parseW3CTraceparent(val string) string {
	parts := strings.Split(strings.TrimSpace(val), "-")
	if len(parts) >= 4 && len(parts[1]) == 32 && strings.Trim(parts[1], "0") != "" && isSafeTraceToken(parts[1]) {
		return parts[1]
	}
	return ""
}

// resolveRequestTraceID 按 X-Trace-Id -> W3C traceparent -> X-Request-ID 优先级解析请求追踪 ID；缺失或非法时签发 UUIDv7。
func resolveRequestTraceID(c *gin.Context) string {
	for _, candidate := range []string{
		strings.TrimSpace(c.GetHeader("X-Trace-Id")),
		parseW3CTraceparent(c.GetHeader("traceparent")),
		strings.TrimSpace(c.GetHeader("X-Request-ID")),
	} {
		if isSafeTraceToken(candidate) {
			return candidate
		}
	}
	return uuid.Must(uuid.NewV7()).String()
}

// requestObservability 为每条请求绑定 Trace ID、回写追踪响应头、采集 Prometheus 耗时指标并打印结构化访问日志。
func requestObservability() gin.HandlerFunc {
	return func(c *gin.Context) {
		traceID := resolveRequestTraceID(c)
		c.Request = c.Request.WithContext(context.WithValue(c.Request.Context(), traceCtxKey{}, traceID))
		c.Header("X-Trace-Id", traceID)
		c.Header("X-Request-ID", traceID)
		start := time.Now()
		c.Next()
		dur := time.Since(start).Seconds()
		path := c.FullPath()
		if path == "" {
			path = "unmatched"
		}
		status := strconv.Itoa(c.Writer.Status())
		erpHTTPRequestsTotal.WithLabelValues(c.Request.Method, path, status).Inc()
		erpHTTPDurationSeconds.WithLabelValues(c.Request.Method, path).Observe(dur)
		// 跳过高频采集探针，避免 /healthz 与 /metrics 刷屏业务访问日志。
		if path != "/healthz" && path != "/metrics" {
			slog.Info("erp.http.request", "trace_id", traceID, "req_id", traceID, "method", c.Request.Method, "path", path, "status", status, "latency_ms", int(dur*1000))
		}
	}
}

// isWriteMethod 判断当前 HTTP 动词是否属于会产生状态变更的写操作方法。
func isWriteMethod(method string) bool {
	return method == http.MethodPost || method == http.MethodPut || method == http.MethodPatch || method == http.MethodDelete
}

// readiness 实现 /readyz 与 /health 就绪探针，实时检查 PostgreSQL 与 Redis 缓存健康状态。
func (a *API) readiness(c *gin.Context) {
	ctx := c.Request.Context()
	if a.svc != nil && a.svc.DB != nil {
		if sqlDB, err := a.svc.DB.DB(); err != nil || sqlDB.PingContext(ctx) != nil {
			failStatus(c, http.StatusServiceUnavailable, 503, "postgres unavailable")
			return
		}
	}
	if a.cache != nil {
		if err := a.cache.Ping(ctx); err != nil {
			failStatus(c, http.StatusServiceUnavailable, 503, "redis unavailable")
			return
		}
	}
	ok(c, gin.H{"status": "up", "db": "ready"})
}

// requireAPIAuth 对所有 /api 业务接口强制校验 Bearer Token（当未配置 apiToken 时放行，兼容无鉴权本地单测模式）。
func (a *API) requireAPIAuth(c *gin.Context) {
	if a.apiToken == "" {
		c.Next()
		return
	}
	authz := strings.TrimSpace(c.GetHeader("Authorization"))
	if len(authz) < 7 || !strings.EqualFold(authz[:7], "Bearer ") {
		failStatus(c, http.StatusUnauthorized, 401, "missing bearer token")
		c.Abort()
		return
	}
	token := strings.TrimSpace(authz[7:])
	// 使用恒定时间比较防时序侧信道探测密钥字节。
	if subtle.ConstantTimeCompare([]byte(token), []byte(a.apiToken)) != 1 {
		failStatus(c, http.StatusUnauthorized, 401, "invalid bearer token")
		c.Abort()
		return
	}
	c.Next()
}

// limitWrite 基于客户端 IP 的有界 LRU 令牌桶执行写请求速率限制，超频拦截返回 429 业务码。
func (a *API) limitWrite(c *gin.Context) {
	if a.limit == nil || !isWriteMethod(c.Request.Method) {
		c.Next()
		return
	}
	ip := c.ClientIP()
	lim, found := a.limit.m.Get(ip)
	if !found || lim == nil {
		lim = rate.NewLimiter(a.limit.rps, a.limit.burst)
		a.limit.m.Add(ip, lim)
	}
	if !lim.Allow() {
		fail(c, 429, "rate limited")
		c.Abort()
		return
	}
	c.Next()
}

// ok、fail、failStatus、write 及 pathID/qint 系列辅助函数统一封装 Gin JSON 响应、路径主键与查询参数解析。
// 为适配 FastMCP 客户端，业务错误（如 404/409/400）保持外层 HTTP 状态码为 200 并在 JSON body.code 字段体现真实业务码。
func ok(c *gin.Context, data any) {
	c.JSON(http.StatusOK, gin.H{"code": 200, "message": "success", "data": data})
}

func fail(c *gin.Context, code int, msg string) {
	failStatus(c, http.StatusOK, code, msg)
}

func failStatus(c *gin.Context, httpStatus, code int, msg string) {
	c.JSON(httpStatus, gin.H{"code": code, "message": msg, "data": nil})
}

func write(c *gin.Context, data any, err error) {
	if err != nil {
		code, msg := erp.Code(err)
		fail(c, code, msg)
		return
	}
	ok(c, data)
}

func pathID(c *gin.Context) (int64, bool) {
	id, err := strconv.ParseInt(c.Param("id"), 10, 64)
	if err != nil || id <= 0 {
		fail(c, 400, "invalid id")
		return 0, false
	}
	return id, true
}

func qint(c *gin.Context, key string, def int) int {
	s := c.Query(key)
	if s == "" {
		return def
	}
	n, err := strconv.Atoi(s)
	if err != nil {
		return def
	}
	return n
}

func qintPtr(c *gin.Context, key string) *int {
	p := qint64Ptr(c, key)
	if p == nil {
		return nil
	}
	n := int(*p)
	return &n
}

func qint64Ptr(c *gin.Context, key string) *int64 {
	s := c.Query(key)
	if s == "" {
		return nil
	}
	n, err := strconv.ParseInt(s, 10, 64)
	if err != nil {
		return nil
	}
	return &n
}

// partGet 先读 15 秒旁路缓存，未命中再回源数据库并异步回填，减轻热点零件明细库表压力。
func (a *API) partGet(c *gin.Context) {
	id, okID := pathID(c)
	if !okID {
		return
	}
	key := "erp:part:" + strconv.FormatInt(id, 10)
	var cached map[string]any
	if a.cache.Get(c.Request.Context(), key, &cached) {
		ok(c, cached)
		return
	}
	view, err := a.svc.GetPart(id)
	if err == nil {
		a.cache.Set(c.Request.Context(), key, view)
	}
	write(c, view, err)
}

func (a *API) partSearch(c *gin.Context) {
	name := c.Query("name")
	if name == "" {
		fail(c, 400, "name is required")
		return
	}
	rows, err := a.svc.SearchParts(name)
	write(c, rows, err)
}

func (a *API) partBySupplier(c *gin.Context) {
	id, okID := pathID(c)
	if !okID {
		return
	}
	rows, err := a.svc.PartsBySupplier(id)
	write(c, rows, err)
}

func (a *API) partPage(c *gin.Context) {
	page, err := a.svc.PageParts(erp.PartQuery{
		Current: qint(c, "current", 1), Size: qint(c, "size", 10),
		Name: c.Query("name"), Category: c.Query("category"), SupplierID: qint64Ptr(c, "supplierId"),
	})
	write(c, page, err)
}

type partBody struct {
	PartCode             string  `json:"partCode"`
	Name                 string  `json:"name"`
	PurchasePrice        float64 `json:"purchasePrice"`
	Model                string  `json:"model"`
	Specification        string  `json:"specification"`
	Unit                 string  `json:"unit"`
	SuggestedRetailPrice float64 `json:"suggestedRetailPrice"`
	StockWarningValue    *int    `json:"stockWarningValue"`
	SupplierID           *int64  `json:"supplierId"`
	Category             string  `json:"category"`
	Description          string  `json:"description"`
}

func (a *API) partCreate(c *gin.Context) {
	var body partBody
	if err := c.ShouldBindJSON(&body); err != nil {
		fail(c, 400, "invalid JSON")
		return
	}
	in := erp.PartInput{
		PartCode: body.PartCode, Name: body.Name, PurchasePrice: body.PurchasePrice,
		Model: body.Model, Specification: body.Specification, Unit: body.Unit,
		SuggestedRetailPrice: body.SuggestedRetailPrice, Category: body.Category,
		Description: body.Description, HasSupplier: body.SupplierID != nil,
	}
	if body.SupplierID != nil {
		in.SupplierID = *body.SupplierID
	}
	if body.StockWarningValue != nil {
		in.StockWarningValue = *body.StockWarningValue
	}
	view, err := a.svc.CreatePart(in)
	if err == nil {
		a.cache.Del(c.Request.Context(), "erp:inventory:warning")
	}
	write(c, view, err)
}

func (a *API) supplierSearch(c *gin.Context) {
	name := c.Query("name")
	if name == "" {
		fail(c, 400, "name is required")
		return
	}
	rows, err := a.svc.SearchSuppliers(name)
	write(c, rows, err)
}

func (a *API) supplierPage(c *gin.Context) {
	page, err := a.svc.PageSuppliers(erp.SupplierQuery{
		Current: qint(c, "current", 1), Size: qint(c, "size", 10),
		Name: c.Query("name"), Status: qintPtr(c, "status"), CreditRating: c.Query("creditRating"),
	})
	write(c, page, err)
}

func (a *API) supplierGet(c *gin.Context) {
	id, okID := pathID(c)
	if !okID {
		return
	}
	view, err := a.svc.GetSupplier(id)
	write(c, view, err)
}

type supplierBody struct {
	SupplierCode  string `json:"supplierCode"`
	Name          string `json:"name"`
	ContactPerson string `json:"contactPerson"`
	Phone         string `json:"phone"`
	Email         string `json:"email"`
	Address       string `json:"address"`
	CreditRating  string `json:"creditRating"`
	Status        *int   `json:"status"`
}

func (a *API) supplierCreate(c *gin.Context) {
	var body supplierBody
	if err := c.ShouldBindJSON(&body); err != nil {
		fail(c, 400, "invalid JSON")
		return
	}
	status := 1
	if body.Status != nil {
		status = *body.Status
	}
	view, err := a.svc.CreateSupplier(erp.SupplierInput{
		SupplierCode: body.SupplierCode, Name: body.Name, ContactPerson: body.ContactPerson,
		Phone: body.Phone, Email: body.Email, Address: body.Address,
		CreditRating: body.CreditRating, Status: status,
	})
	write(c, view, err)
}

func (a *API) supplierStatus(c *gin.Context) {
	id, okID := pathID(c)
	if !okID {
		return
	}
	status, err := strconv.Atoi(c.Query("status"))
	if err != nil {
		fail(c, 400, "status is required")
		return
	}
	view, err := a.svc.UpdateSupplierStatus(id, status)
	write(c, view, err)
}

type orderBody struct {
	OrderNumber string   `json:"orderNumber"`
	TotalAmount *float64 `json:"totalAmount"`
	CreatedBy   string   `json:"createdBy"`
	Remark      string   `json:"remark"`
	OrderDetail []struct {
		PartID    int64   `json:"partId"`
		Quantity  int     `json:"quantity"`
		UnitPrice float64 `json:"unitPrice"`
		Remark    string  `json:"remark"`
	} `json:"orderDetail"`
}

func toOrder(body orderBody) erp.OrderInput {
	in := erp.OrderInput{
		OrderNumber: body.OrderNumber,
		TotalAmount: body.TotalAmount,
		CreatedBy:   body.CreatedBy,
		Remark:      body.Remark,
	}
	for _, d := range body.OrderDetail {
		in.Details = append(in.Details, erp.DetailInput{
			PartID: d.PartID, Quantity: d.Quantity, UnitPrice: d.UnitPrice, Remark: d.Remark,
		})
	}
	return in
}

// orderCreate 下采购单；当 DTM 屏障拦截到同 orderNumber 并发重试（repeated=true）时返回特定幂等提示但同样保持 200 成功。
func (a *API) orderCreate(c *gin.Context) {
	var body orderBody
	if err := c.ShouldBindJSON(&body); err != nil {
		fail(c, 400, "invalid JSON")
		return
	}
	in := toOrder(body)
	if hdrUser := strings.TrimSpace(c.GetHeader("X-User-Id")); hdrUser != "" {
		in.CreatedBy = hdrUser
	}
	view, repeated, err := a.svc.CreateOrder(in)
	if err != nil {
		write(c, nil, err)
		return
	}
	if repeated {
		c.JSON(http.StatusOK, gin.H{"code": 200, "message": "order already exists", "data": view})
		return
	}
	ok(c, view)
}

func (a *API) orderUpdate(c *gin.Context) {
	id, okID := pathID(c)
	if !okID {
		return
	}
	var body orderBody
	if err := c.ShouldBindJSON(&body); err != nil {
		fail(c, 400, "invalid JSON")
		return
	}
	view, err := a.svc.UpdateOrder(id, toOrder(body))
	write(c, view, err)
}

func (a *API) orderPage(c *gin.Context) {
	page, err := a.svc.PageOrders(erp.OrderQuery{
		Current: qint(c, "current", 1), Size: qint(c, "size", 10),
		OrderNumber: c.Query("orderNumber"), Status: qintPtr(c, "status"),
		Start: c.Query("startDate"), End: c.Query("endDate"),
	})
	write(c, page, err)
}

func (a *API) orderGet(c *gin.Context) {
	id, okID := pathID(c)
	if !okID {
		return
	}
	view, err := a.svc.GetOrder(id)
	write(c, view, err)
}

func (a *API) orderDetails(c *gin.Context) {
	rows, err := a.svc.SearchDetails(erp.DetailQuery{
		PartName: c.Query("partName"), Start: c.Query("startDate"), End: c.Query("endDate"),
	})
	write(c, rows, err)
}

func (a *API) orderStats(c *gin.Context) {
	view, err := a.svc.Statistics(c.Query("startDate"), c.Query("endDate"))
	write(c, view, err)
}

func (a *API) orderStatus(c *gin.Context) {
	id, okID := pathID(c)
	if !okID {
		return
	}
	status, err := strconv.Atoi(c.Query("status"))
	if err != nil {
		fail(c, 400, "status is required")
		return
	}
	actorUserID := strings.TrimSpace(c.GetHeader("X-User-Id"))
	view, err := a.svc.UpdateOrderStatus(id, status, actorUserID)
	write(c, view, err)
}

func (a *API) invWarning(c *gin.Context) {
	const key = "erp:inventory:warning"
	var cached []map[string]any
	if a.cache.Get(c.Request.Context(), key, &cached) {
		ok(c, cached)
		return
	}
	rows, err := a.svc.Warning()
	if err == nil {
		a.cache.Set(c.Request.Context(), key, rows)
	}
	write(c, rows, err)
}

func (a *API) invPage(c *gin.Context) {
	page, err := a.svc.PageInventory(erp.InventoryQuery{
		Current: qint(c, "current", 1), Size: qint(c, "size", 10),
		PartName: c.Query("partName"), WarehouseLocation: c.Query("warehouseLocation"),
	})
	write(c, page, err)
}

func (a *API) invCheck(c *gin.Context) {
	view, err := a.svc.Check()
	write(c, view, err)
}

// inbound 与 outbound 统一委托至 stock()：执行原子入出库后主动淘汰预警与关联零件缓存，避免脏数据滞留 15 秒窗口。
func (a *API) inbound(c *gin.Context)  { a.stock(c, 1) }
func (a *API) outbound(c *gin.Context) { a.stock(c, -1) }

func (a *API) stock(c *gin.Context, sign int) {
	partID, err := strconv.ParseInt(c.Query("partId"), 10, 64)
	qty, err2 := strconv.Atoi(c.Query("quantity"))
	if err != nil || err2 != nil || partID <= 0 || qty <= 0 {
		fail(c, 400, "partId and quantity > 0 are required")
		return
	}
	reqID := strings.TrimSpace(c.Query("requestId"))
	if reqID == "" {
		reqID = strings.TrimSpace(c.GetHeader("X-Idempotency-Key"))
	}
	view, err := a.svc.ChangeStock(partID, sign*qty, c.Query("warehouseLocation"), reqID)
	if err == nil {
		a.cache.Del(c.Request.Context(),
			"erp:inventory:warning",
			"erp:part:"+strconv.FormatInt(partID, 10),
		)
	}
	write(c, view, err)
}

func (a *API) invGet(c *gin.Context) {
	id, okID := pathID(c)
	if !okID {
		return
	}
	view, err := a.svc.GetInventory(id)
	write(c, view, err)
}

func (a *API) authLogin(c *gin.Context) {
	var body struct {
		Username string `json:"username"`
		Password string `json:"password"`
	}
	if err := c.ShouldBindJSON(&body); err != nil {
		failStatus(c, http.StatusBadRequest, 400, "invalid login request body")
		return
	}
	view, err := a.svc.AuthenticateUser(body.Username, body.Password)
	if err != nil {
		if err == erp.ErrInvalidCredentials {
			failStatus(c, http.StatusUnauthorized, 401, "invalid username or password")
			return
		}
		if err == erp.ErrAccountDisabled {
			failStatus(c, http.StatusForbidden, 403, "account is disabled")
			return
		}
		failStatus(c, http.StatusBadRequest, 400, err.Error())
		return
	}
	ok(c, view)
}
