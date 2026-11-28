// Package cache 提供基于 Redis 的轻量级旁路缓存（Cache-Aside）能力，用于加速零件详情与库存预警等高频只读查询。
//
// 【架构定位】
// 1. 故障隔离与优雅降级：缓存被设计为纯粹的性能加速层而非强依赖。当 Redis 未配置或启动期连通失败时，
//    内部客户端 rdb 为 nil，所有读操作直接返回未命中（false），所有写/删操作静默空跑（No-Op），
//    调用方会自动回源 PostgreSQL，确保主链路高可用；
// 2. 弱一致性策略：写入固定采用 15 秒短 TTL，并在上层发生零件创建或出入库变更时主动调用 Del 失效相关键；
// 3. 并发安全：底层 go-redis *redis.Client 自带线程安全连接池，单一 *Cache 实例可被多个 HTTP 请求协程安全共享。
package cache

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"
)

// KeyPrefix 强制隔离仿真 ERP 缓存键空间，严防与宿主机其他系统共享 Redis 时发生键冲突。
const KeyPrefix = "erp_sim:"

func prefixed(key string) string {
	if strings.HasPrefix(key, KeyPrefix) {
		return key
	}
	return KeyPrefix + key
}

// Cache 封装可选的 Redis 客户端与全局默认过期时间。
// 当 Cache 为 nil 或其内部 rdb 为 nil 时，整体处于安全的旁路降级模式（读恒不中、写恒空跑）。
type Cache struct {
	// rdb 为底层并发安全的 Redis 连接池客户端；为 nil 表示缓存未启用。
	rdb *redis.Client
	// ttl 为缓存键写入时的统一生存时间（默认 15 秒）。
	ttl time.Duration
}

// Try 尝试连接指定地址的 Redis 并执行 300ms 快速健康探测（Fail-Fast）。
// 若地址为空或 Ping 超时/失败，立即释放客户端并返回禁用状态的降级 *Cache，绝不拖慢或阻塞服务启动。
func Try(addr string) *Cache {
	if addr == "" {
		return &Cache{}
	}
	rdb := redis.NewClient(&redis.Options{Addr: addr})
	// 启动探测限制在 300ms 内完成，避免无 Redis 的本地/测试环境启动卡顿。
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	if err := rdb.Ping(ctx).Err(); err != nil {
		_ = rdb.Close()
		return &Cache{}
	}
	return &Cache{rdb: rdb, ttl: 15 * time.Second}
}

// Enabled 报告缓存客户端当前是否已启用且底层连接已初始化；对 nil 接收者调用同样安全。
func (c *Cache) Enabled() bool { return c != nil && c.rdb != nil }

// Ping 探测 Redis 连通性，供 /readyz 就绪探针调用；当缓存处于降级未启用状态时直接返回 nil 放行。
func (c *Cache) Ping(ctx context.Context) error {
	if !c.Enabled() {
		return nil
	}
	return c.rdb.Ping(ctx).Err()
}

// Close 关闭底层 Redis 连接池并释放资源；当接收者或底层客户端为 nil 时安全返回。
func (c *Cache) Close() {
	if c != nil && c.rdb != nil {
		_ = c.rdb.Close()
	}
}

// Get 按键读取 JSON 序列化缓存并反序列化到 dest。
// 返回 true 表示命中且反序列化成功；当缓存未启用、键不存在、Redis 报错或 JSON 损坏时均返回 false，引导调用方回源数据库。
func (c *Cache) Get(ctx context.Context, key string, dest any) bool {
	if !c.Enabled() {
		return false
	}
	raw, err := c.rdb.Get(ctx, prefixed(key)).Bytes()
	if err != nil {
		return false
	}
	return json.Unmarshal(raw, dest) == nil
}

// Set 将业务对象 v 序列化为 JSON 并以固定短 TTL（15 秒）写入 Redis。
// 作为旁路加速层的尽力而为（Best-Effort）操作，序列化或 Redis 写入失败时静默忽略，不影响主业务响应。
func (c *Cache) Set(ctx context.Context, key string, v any) {
	if !c.Enabled() {
		return
	}
	raw, err := json.Marshal(v)
	if err != nil {
		return
	}
	_ = c.rdb.Set(ctx, prefixed(key), raw, c.ttl).Err()
}

// Del 批量删除一个或多个缓存键，常在业务写操作提交后调用以主动清理陈旧缓存。
// 当缓存未启用或未传入任何键时直接返回；底层删除错误会被静默忽略（最终由 15 秒短 TTL 兜底过期）。
func (c *Cache) Del(ctx context.Context, keys ...string) {
	if !c.Enabled() || len(keys) == 0 {
		return
	}
	prefixedKeys := make([]string, len(keys))
	for i, k := range keys {
		prefixedKeys[i] = prefixed(k)
	}
	_ = c.rdb.Del(ctx, prefixedKeys...).Err()
}
