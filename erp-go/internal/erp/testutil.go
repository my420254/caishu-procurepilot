// 【模块定位】
// testutil.go 为单元/集成测试提供 PostgreSQL 随机临时 Schema 隔离辅助能力，
// 保证多个测试用例并行或重复执行时库表与演示数据互不干扰、用后自动销毁。
package erp

import (
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"net/url"
	"os"
	"testing"

	"gorm.io/gorm"
)

// OpenTestDB 为单个测试用例创建独立的随机 PostgreSQL Schema，依次完成表迁移（Migrate）
// 与初始种子数据灌入（Seed），并向 testing.TB 注册 Cleanup 钩子在测试结束后级联清理 Schema 与连接池。
func OpenTestDB(t testing.TB) *gorm.DB {
	t.Helper()
	// 优先读取专用于测试的环境变量；未设置时回退至本地默认开发 PostgreSQL 实例。
	baseDSN := os.Getenv("ERP_TEST_POSTGRES_DSN")
	if baseDSN == "" {
		baseDSN = "postgresql://postgres:123456@127.0.0.1:15432/erp?sslmode=disable"
	}
	// 生成 12 位随机十六进制后缀，确保并发测试用例各自落入互斥的 Schema 命名空间。
	var b [6]byte
	_, _ = rand.Read(b[:])
	schema := "erp_test_" + hex.EncodeToString(b[:])

	// 先以管理连接创建隔离 Schema，避免污染主库的 public 默认命名空间。
	adminDB, err := Open(baseDSN)
	if err != nil {
		t.Fatalf("open postgres admin: %v", err)
	}
	if err := adminDB.Exec(fmt.Sprintf(`CREATE SCHEMA "%s"`, schema)).Error; err != nil {
		t.Fatalf("create test schema %s: %v", schema, err)
	}

	// 将 search_path 查询参数固定指向该新建临时 Schema，后续建表与事务均在其内闭环执行。
	u, err := url.Parse(baseDSN)
	if err != nil {
		t.Fatalf("parse test dsn: %v", err)
	}
	q := u.Query()
	q.Set("search_path", schema)
	u.RawQuery = q.Encode()

	db, err := Open(u.String())
	if err != nil {
		_ = adminDB.Exec(fmt.Sprintf(`DROP SCHEMA IF EXISTS "%s" CASCADE`, schema))
		t.Fatalf("open schema db: %v", err)
	}
	if err := Migrate(db); err != nil {
		t.Fatalf("migrate test schema: %v", err)
	}
	if err := Seed(db); err != nil {
		t.Fatalf("seed test schema: %v", err)
	}

	// 测试无论通过或失败，均在清理阶段先断开业务连接池再级联 DROP 整个测试 Schema，做到零残留。
	t.Cleanup(func() {
		if sqlDB, err := db.DB(); err == nil && sqlDB != nil {
			_ = sqlDB.Close()
		}
		_ = adminDB.Exec(fmt.Sprintf(`DROP SCHEMA IF EXISTS "%s" CASCADE`, schema))
		if sqlAdmin, err := adminDB.DB(); err == nil && sqlAdmin != nil {
			_ = sqlAdmin.Close()
		}
	})
	return db
}
