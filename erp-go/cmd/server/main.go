// Command server 是 erp-go 服务的命令行入口二进制进程。
//
// 【架构定位】
// erp-go 是面向 MCP Agent 与业务前端的轻量级 ERP 后端服务，对外提供零件、供应商、
// 采购订单与库存管理等 23 个标准 HTTP/JSON 接口以及运维可观测端点。
// 本入口作为整套服务的依赖装配根（Composition Root），负责按确定顺序完成：
//  1. 初始化全局结构化 JSON 日志器（log/slog）；
//  2. 建立 PostgreSQL 连接池，并依次执行幂等 Schema 迁移（erp.Migrate）与演示种子数据初始化（erp.Seed）；
//  3. 启动期快速探测可选 Redis 缓存（cache.Try），连不上时自动降级直读主库而不阻断启动；
//  4. 解析写接口限流阈值（ERP_RATE_RPS）与 Bearer 写鉴权令牌（ERP_API_TOKEN），装配 Gin 路由；
//  5. 配置防慢速攻击超时的标准库 http.Server，在收到 SIGINT/SIGTERM 时预留 10 秒排空在途请求并优雅下线。
package main

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"erp-go/internal/cache"
	"erp-go/internal/erp"
	"erp-go/internal/httpapi"

	"github.com/gin-gonic/gin"
)

// main 完成服务全生命周期编排：初始化日志 -> 装配存储与缓存 -> 启动 HTTP 监听 -> 响应信号优雅停机。
func main() {
	// 1. 初始化 JSON 格式的结构化日志器并设为全局默认，便于容器采集与通过 trace_id 检索链路日志。
	logger := slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{Level: slog.LevelInfo}))
	slog.SetDefault(logger)

	// 2. 读取核心运行配置：PostgreSQL 连接串、独立 Schema（默认 erp_sim）、HTTP 监听端口以及写接口鉴权令牌。
	dsn := env("ERP_DSN", "postgresql://postgres:123456@127.0.0.1:15432/erp?sslmode=disable")
	pgSchema := env("ERP_PG_SCHEMA", "erp_sim")
	addr := env("ERP_HTTP_ADDR", ":8081")
	apiToken := os.Getenv("ERP_API_TOKEN")

	// 3. 初始化 PostgreSQL 主库连接池（逻辑隔离至 erp_sim Schema），并确保进程退出时关闭底层 *sql.DB。
	db, err := erp.OpenWithSchema(dsn, pgSchema)
	if err != nil {
		logger.Error("erp.db.open_failed", "err", err)
		os.Exit(1)
	}
	sqlDB, _ := db.DB()
	defer func() {
		if sqlDB != nil {
			_ = sqlDB.Close()
		}
	}()

	// 按先建表迁移、后幂等写入种子数据的顺序初始化库表与演示物料目录。
	if err := erp.Migrate(db); err != nil {
		logger.Error("erp.db.migrate_failed", "err", err)
		os.Exit(1)
	}
	if err := erp.Seed(db); err != nil {
		logger.Error("erp.db.seed_failed", "err", err)
		os.Exit(1)
	}
	if strings.ToLower(strings.TrimSpace(os.Getenv("ERP_MINIMAL_SEED"))) != "true" {
		if err := erp.SeedExtendedDemo(db); err != nil {
			logger.Error("erp.db.seed_extended_failed", "err", err)
			os.Exit(1)
		}
	}

	// 4. 探测可选 Redis 旁路缓存：默认不连接任何 Redis（严防触碰宿主机其它服务）；仅显式配置 REDIS_ADDR 时启用，300ms 内未连通自动退化为全穿透模式。
	c := cache.Try(env("REDIS_ADDR", ""))
	defer c.Close()
	if c.Enabled() {
		logger.Info("erp.redis.enabled")
	} else {
		logger.Warn("erp.redis.disabled_fallback_to_db")
	}

	// 5. 切换 Gin 至 ReleaseMode 屏蔽启动调试输出，并解析单 IP 写接口速率上限（默认 50 RPS，设为 0 关闭限流）。
	gin.SetMode(gin.ReleaseMode)
	rps := 50.0
	if rawRPS := strings.TrimSpace(env("ERP_RATE_RPS", "")); rawRPS != "" {
		if parsed, err := strconv.ParseFloat(rawRPS, 64); err == nil && parsed >= 0 {
			rps = parsed
		} else {
			logger.Warn("erp.rate_rps.invalid", "value", rawRPS, "fallback", rps)
		}
	}

	// 装配业务服务、缓存、限流器与写鉴权中间件，并构造具备完备超时防线的标准库 http.Server：
	// - ReadHeaderTimeout: 5s 防御 Slowloris 慢速请求头耗尽连接池；
	// - ReadTimeout: 15s 限制完整请求体读取耗时；
	// - WriteTimeout: 30s 限制响应写回耗时；
	// - IdleTimeout: 60s 回收空闲的 HTTP Keep-Alive 长连接。
	engine := httpapi.NewWithAuth(erp.New(db), c, rps, apiToken)
	srv := &http.Server{
		Addr:              addr,
		Handler:           engine,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      30 * time.Second,
		IdleTimeout:       60 * time.Second,
	}

	// 6. 注册 SIGINT（Ctrl+C）与 SIGTERM（容器/systemd 停止信号）上下文监听，用于驱动优雅下线。
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	// 在独立协程启动监听（使用容量为 1 的缓冲通道，避免信号分支先触发时后台 goroutine 发送阻塞泄漏）。
	errCh := make(chan error, 1)
	go func() {
		logger.Info("erp.http.listening", "addr", addr, "db_driver", db.Dialector.Name())
		errCh <- srv.ListenAndServe()
	}()

	// 同时等待服务异常退出或外部停机信号：
	// 若端口占用等原因导致 ListenAndServe 立即失败（非 http.ErrServerClosed），直接以错误码 1 退出。
	select {
	case err := <-errCh:
		if err != nil && !errors.Is(err, http.ErrServerClosed) {
			logger.Error("erp.http.fatal", "err", err)
			os.Exit(1)
		}
		return
	case <-ctx.Done():
		logger.Info("erp.http.shutdown_signal_received")
	}

	// 收到停机信号后，停止接收新连接并为在途 HTTP 请求提供最长 10 秒的处理排空窗口；
	// 待 Shutdown 返回后再由上方的 defer 依次关闭 Redis 与 PostgreSQL 连接池。
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := srv.Shutdown(shutdownCtx); err != nil {
		logger.Error("erp.http.shutdown_error", "err", err)
	}
	logger.Info("erp.http.stopped")
}

// env 读取指定环境变量；若未设置或为空字符串，则回退返回默认值 def。
func env(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}
