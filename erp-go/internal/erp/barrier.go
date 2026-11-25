// 【模块定位】
// barrier.go 封装基于 DTM（dtm-labs/client/dtmcli）的 PostgreSQL 分布式子事务屏障能力，
// 以及核心领域错误类型（参数校验错误 ValidationError 与业务冲突哨兵错误）。
// 它将外部请求的幂等去重记录（barriers 表）与业务写操作绑定在同一数据库本地事务内原子提交，
// 从而在网络重试或高并发重复请求下保证订单创建与库存扣减“至多执行一次”。

package erp

import (
	"database/sql"
	"errors"

	"github.com/dtm-labs/client/dtmcli"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

func init() {
	// 固定使用 barriers 作为本地事务屏障表名，与 Barrier.TableName() 保持一致。
	dtmcli.SetBarrierTableName("barriers")
	// 并发安全关键：dtmcli.SetCurrentDBType 内部会无锁修改包级全局变量 dtmimp.currentDBType（默认 MySQL）。
	// 必须在包 init() 单线程初始化阶段一次性设定为 PostgreSQL 方言，否则在 HTTP 请求并发期调用会导致 Data Race；
	// 设为 DBTypePostgres 后，dtmcli 插入屏障表时会自动生成 "ON CONFLICT ON CONSTRAINT uniq_barrier DO NOTHING"。
	dtmcli.SetCurrentDBType(dtmcli.DBTypePostgres)
}

// ValidationError 标识客户端输入参数非法或前置业务状态不满足条件的校验错误。
// 上层 erp.Code 会将其映射为 JSON 业务码 400。
type ValidationError struct {
	// Msg 为面向调用方的可读错误描述。
	Msg string
}

// Error 实现标准库 error 接口，返回校验失败原因。
func (e ValidationError) Error() string { return e.Msg }

// errVal 是构造 ValidationError 的包内便捷辅助函数。
func errVal(msg string) error { return ValidationError{Msg: msg} }

// 领域哨兵错误定义：
// - errDuplicate 表示 DTM 屏障检测到重复请求，上层通常将其视为幂等成功；
// - 其余四类冲突错误（库存不足、非法状态流转、编码重复）会被 erp.Code 映射为 JSON 业务码 409。
var (
	errDuplicate               = errors.New("duplicate barrier")
	errInsufficientStock       = errors.New("insufficient stock")
	errIllegalStatusTransition = errors.New("illegal status transition")
	errSelfApprovalForbidden   = errors.New("SoD violation: creator cannot approve own order")
	errPartCodeExists          = errors.New("partCode already exists")
	errSupplierCodeExists      = errors.New("supplierCode already exists")
)

// Call 在 PostgreSQL 本地事务的 DTM 子事务屏障（BranchBarrier）保护下执行业务回调 busi。
// 参数：
//   - db: GORM 主数据库连接池；
//   - transType: 事务模式（如 "saga"）；
//   - gid: 全局事务/幂等键（如订单号或 "stock:" + requestID）；
//   - branchID: 分支序号（如 "01"）；
//   - op: 分支动作类型（如 "action"）；
//   - busi: 需要在屏障保护下原子执行的业务回调函数，接收绑定在同一 *sql.Tx 上的 *gorm.DB。
//
// 返回：
//   - 若该 (transType, gid, branchID, op, barrier_id) 已成功提交过，返回 errDuplicate；
//   - 若业务回调返回错误，整个事务（含屏障插入与业务 SQL）一并回滚并返回对应错误。
func Call(db *gorm.DB, transType, gid, branchID, op string, busi func(tx *gorm.DB) error) error {
	// dtmcli 的 BranchBarrier.CallWithDB 原生接收标准库 *sql.DB 并自行开启 *sql.Tx。
	sqlDB, err := db.DB()
	if err != nil {
		return err
	}
	bb := &dtmcli.BranchBarrier{
		TransType: transType,
		Gid:       gid,
		BranchID:  branchID,
		Op:        op,
	}
	// executed 用于精确捕捉 Saga action 等分支的重复请求：
	// 在 dtmcli 内部实现中，当 InsertBarrier 触发 uniq_barrier 唯一冲突导致影响行数为 0 时，
	// 仅 MsgDoOp 会直接返回 dtmcli.ErrDuplicated；而 Saga action 分支会跳过 busiCall 并静默返回 nil。
	// 因此需要同时检查 errors.Is(err, dtmcli.ErrDuplicated) 与 (err == nil && !executed)。
	executed := false
	err = bb.CallWithDB(sqlDB, func(sqlTx *sql.Tx) error {
		executed = true
		// 将 dtmcli 已经开启并写入屏障记录的 *sql.Tx 反向包装为 *gorm.DB，
		// 确保业务 SQL 与屏障表记录处于同一 PostgreSQL 本地事务内，同时开启 TranslateError 统一转换驱动错误。
		txGorm, gerr := gorm.Open(
			postgres.New(postgres.Config{Conn: sqlTx}),
			&gorm.Config{Logger: logger.Default.LogMode(logger.Warn), TranslateError: true},
		)
		if gerr != nil {
			return gerr
		}
		return busi(txGorm)
	})
	if errors.Is(err, dtmcli.ErrDuplicated) || (err == nil && !executed) {
		return errDuplicate
	}
	return err
}
