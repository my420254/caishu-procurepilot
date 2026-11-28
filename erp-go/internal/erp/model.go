// Package erp 实现 erp-go 的核心领域模型、PostgreSQL 持久层、DTM 事务屏障与业务编排逻辑。
//
// 【架构定位】
// 本包处于服务分层架构的领域与数据访问层，向上为 httpapi 层提供与 FastMCP 工具契约完全对齐的
// 零件、供应商、采购订单及库存台账读写能力，向下基于 GORM + PostgreSQL 与 dtmcli 保证并发一致性与幂等性。
package erp

import "time"

// 以下表结构字段与 JSON 输出命名严格对齐上层 MCP 工具契约：
// 分别对应供应商（suppliers）、零件（parts）、库存（inventories）、订单（orders）、订单明细（order_details）。

// Supplier 表示零件供应商主数据实体，对应 PostgreSQL `suppliers` 表。
type Supplier struct {
	ID            int64  `gorm:"primaryKey" json:"id"`
	SupplierCode  string `gorm:"size:64;not null;uniqueIndex" json:"supplierCode"` // 供应商唯一编码，重复创建会触发 409 冲突
	Name          string `gorm:"size:128;not null;index" json:"name"`             // 供应商名称，支持模糊检索
	ContactPerson string `gorm:"size:64" json:"contactPerson"`                    // 联系人姓名
	Phone         string `gorm:"size:32" json:"phone"`                            // 联系电话
	Email         string `gorm:"size:128" json:"email"`                           // 联系邮箱
	Address       string `gorm:"size:256" json:"address"`                         // 办公/发货地址
	CreditRating  string `gorm:"size:8;index" json:"creditRating"`                // 信用评级（允许空或 A/B/C/D）
	Status        int    `gorm:"not null;default:1;index" json:"status"`          // 合作状态：1 启用，0 停用
}

// Part 表示机械/电控零件主数据实体，对应 PostgreSQL `parts` 表。
type Part struct {
	ID                   int64   `gorm:"primaryKey" json:"id"`
	PartCode             string  `gorm:"size:64;not null;uniqueIndex" json:"partCode"` // 零件唯一物料编码，重复创建会触发 409 冲突
	Name                 string  `gorm:"size:128;not null;index" json:"name"`          // 零件名称（如“谐波减速机”、“伺服电机”）
	Model                string  `gorm:"size:64" json:"model"`                         // 规格型号
	Specification        string  `gorm:"size:128" json:"specification"`                // 技术参数说明
	Unit                 string  `gorm:"size:16" json:"unit"`                          // 计量单位（如“台”、“个”）
	PurchasePrice        float64 `gorm:"not null" json:"purchasePrice"`                // 采购单价（用于订单校验与库存总值核算）
	SuggestedRetailPrice float64 `json:"suggestedRetailPrice"`                         // 建议零售价
	StockWarningValue    int     `gorm:"not null;default:0" json:"stockWarningValue"`  // 默认安全库存阈值，首次入库建档时同步为 SafetyStock
	SupplierID           int64   `gorm:"index" json:"supplierId"`                      // 关联供应商 ID（0 表示未绑定供应商）
	Category             string  `gorm:"size:64;index" json:"category"`                // 零件分类（如“传动”、“驱动”、“传感”）
	Description          string  `gorm:"size:512" json:"description"`                  // 补充描述信息
}

// Inventory 表示单个零件的实时库存台账，对应 PostgreSQL `inventories` 表。
// 通过 PartID 唯一索引确保每种零件仅对应一条库存汇总记录，从而支持高并发下的原子条件扣减。
type Inventory struct {
	ID                int64  `gorm:"primaryKey" json:"id"`
	PartID            int64  `gorm:"not null;uniqueIndex" json:"partId"`           // 关联零件 ID（全局唯一约束）
	CurrentQuantity   int    `gorm:"not null" json:"currentQuantity"`              // 当前可用库存数量（出库时通过 SQL 条件保障 >= 0）
	SafetyStock       int    `gorm:"not null" json:"safetyStock"`                  // 安全库存阈值；CurrentQuantity < SafetyStock 时触发预警
	WarehouseLocation string `gorm:"size:64;index" json:"warehouseLocation"`       // 所在库位编号（如“试验台库-A”）
}

// Order 表示采购订单主表实体，对应 PostgreSQL `orders` 表。
// 状态流转遵循严格线性状态机：0 待审核 -> 1 已审核 -> 2 已发货 -> 3 已收货 -> 4 已完成。
// OrderTime 与 Details 标记 json:"-"，对外统一通过 Service.orderView 格式化为 "orderTime" 字符串和 "orderDetail" 数组。
type Order struct {
	ID          int64         `gorm:"primaryKey" json:"id"`
	OrderNumber string        `gorm:"size:64;not null;uniqueIndex" json:"orderNumber"` // 订单唯一编号，同时用作创建订单 DTM 屏障的 gid
	TotalAmount float64       `gorm:"not null" json:"totalAmount"`                     // 订单总金额（由服务端按明细行精确汇总）
	Status      int           `gorm:"not null;default:0;index" json:"status"`          // 订单状态（新建强制为 0 待审核）
	CreatedBy   string        `gorm:"size:64;index" json:"createdBy"`                  // 制单人 user_id（用于 SoD 防自审自批校验）
	Remark      string        `gorm:"size:512" json:"remark"`                          // 订单备注
	OrderTime   time.Time     `gorm:"not null;index" json:"-"`                         // 下单时间（视图层格式化为 "2006-01-02 15:04:05"）
	Details     []OrderDetail `gorm:"foreignKey:OrderID" json:"-"`                     // 一对多关联订单明细行
}

// OrderDetail 表示采购订单下的单条零件明细，对应 PostgreSQL `order_details` 表。
type OrderDetail struct {
	ID        int64   `gorm:"primaryKey" json:"id"`
	OrderID   int64   `gorm:"not null;index" json:"orderId"` // 所属订单 ID
	PartID    int64   `gorm:"not null;index" json:"partId"`  // 采购零件 ID
	Quantity  int     `gorm:"not null" json:"quantity"`      // 采购数量（>= 1）
	UnitPrice float64 `gorm:"not null" json:"unitPrice"`     // 明细单价（>= 0）
	Remark    string  `gorm:"size:256" json:"remark"`        // 明细行备注
}

// Barrier 是本地分布式子事务屏障记录表，对应 PostgreSQL `barriers` 表。
// 字段集合与联合唯一约束名 `uniq_barrier` 严格匹配 dtm-labs/client 的表结构规范，
// 通过 (trans_type, gid, branch_id, op, barrier_id) 五元组实现事务级防重与幂等去重。
type Barrier struct {
	ID         int64     `gorm:"primaryKey"`
	TransType  string    `gorm:"column:trans_type;size:45;not null;uniqueIndex:uniq_barrier"` // 事务协议类型（如 "saga"）
	Gid        string    `gorm:"column:gid;size:128;not null;uniqueIndex:uniq_barrier"`       // 全局唯一业务幂等标识
	BranchID   string    `gorm:"column:branch_id;size:128;not null;uniqueIndex:uniq_barrier"` // 分支事务 ID
	Op         string    `gorm:"column:op;size:45;not null;uniqueIndex:uniq_barrier"`         // 分支操作类型（如 "action"）
	BarrierID  string    `gorm:"column:barrier_id;size:45;not null;uniqueIndex:uniq_barrier"` // 屏障递增序号（dtmcli 自动生成如 "01"）
	Reason     string    `gorm:"column:reason;size:45"`                                       // 屏障记录写入原因（用于区分正常分支与空补偿）
	CreateTime time.Time                                                                      // 屏障创建时间
}

// TableName 显式指定 GORM 表名为 "barriers"，与 barrier.go 中 init() 注册的表名完全一致。
func (Barrier) TableName() string { return "barriers" }

// User 表示外部企业 ERP / SSO 员工身份主表实体，对应 PostgreSQL `users` 表。
// 密码使用 PBKDF2-HMAC-SHA256 加盐哈希存储，仅由 erp-go 内部认证接口校验。
type User struct {
	ID           int64     `gorm:"primaryKey" json:"id"`
	Username     string    `gorm:"size:64;not null;uniqueIndex" json:"username"`
	DisplayName  string    `gorm:"size:64;not null" json:"displayName"`
	Role         string    `gorm:"size:32;not null;index" json:"role"`
	PasswordHash string    `gorm:"size:256;not null" json:"-"`
	IsActive     bool      `gorm:"not null;default:true" json:"isActive"`
	CreatedAt    time.Time `gorm:"autoCreateTime" json:"createdAt"`
}

