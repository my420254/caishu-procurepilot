// 【模块定位】
// store.go 负责 PostgreSQL 数据库连接池初始化、GORM 模型迁移与约束升级、通用分页/模糊转义辅助、
// 零件与供应商主数据查询写入，以及面向 FastMCP 协议的统一 JSON 错误码映射与订单视图组装。
package erp

import (
	"errors"
	"fmt"
	"net/url"
	"regexp"
	"strings"
	"time"

	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

var validSchemaRe = regexp.MustCompile(`^[a-zA-Z_][a-zA-Z0-9_]*$`)

// OpenWithSchema 确保目标 Schema（默认 erp_sim）存在并将连接池 search_path 绑定到该 Schema，
// 实现智能体表（public）与仿真 ERP 业务表（erp_sim）在单一 PostgreSQL 实例内的逻辑隔离。
func OpenWithSchema(dsn, schema string) (*gorm.DB, error) {
	s := strings.TrimSpace(schema)
	if s == "" || s == "public" {
		return Open(dsn)
	}
	if !validSchemaRe.MatchString(s) {
		return nil, errVal("invalid ERP_PG_SCHEMA name")
	}
	if err := validatePostgresDSN(dsn); err != nil {
		return nil, err
	}
	adminDB, err := Open(dsn)
	if err != nil {
		return nil, err
	}
	if err := adminDB.Exec(fmt.Sprintf(`CREATE SCHEMA IF NOT EXISTS "%s"`, s)).Error; err != nil {
		if sqlAdmin, dbErr := adminDB.DB(); dbErr == nil && sqlAdmin != nil {
			_ = sqlAdmin.Close()
		}
		return nil, err
	}
	if sqlAdmin, dbErr := adminDB.DB(); dbErr == nil && sqlAdmin != nil {
		_ = sqlAdmin.Close()
	}

	if strings.Contains(dsn, "://") {
		u, err := url.Parse(dsn)
		if err != nil {
			return nil, err
		}
		q := u.Query()
		q.Set("search_path", s)
		u.RawQuery = q.Encode()
		return Open(u.String())
	}
	return Open(dsn + " search_path=" + s)
}

// validatePostgresDSN 在建连前校验数据源字符串是否合法且明确指向 PostgreSQL 协议，
// 防止误传 SQLite 文件路径或空字符串导致服务在不兼容方言下悄然降级。
func validatePostgresDSN(dsn string) error {
	trimmed := strings.TrimSpace(dsn)
	if trimmed == "" {
		return errVal("empty postgres DSN")
	}
	if strings.Contains(trimmed, "://") {
		u, err := url.Parse(trimmed)
		if err != nil || (u.Scheme != "postgres" && u.Scheme != "postgresql") {
			return errVal("unsupported database DSN scheme; PostgreSQL required")
		}
		return nil
	}
	if !strings.Contains(strings.ToLower(trimmed), "host=") {
		return errVal("unsupported database DSN; PostgreSQL required")
	}
	return nil
}

// Open 校验 DSN 后打开 PostgreSQL GORM 实例，并配置高并发连接池上限与复用时长。
// TranslateError=true 使 GORM 将底层驱动独有的错误（如 pgconn 23505 唯一冲突）统一转为 gorm.ErrDuplicatedKey。
func Open(dsn string) (*gorm.DB, error) {
	if err := validatePostgresDSN(dsn); err != nil {
		return nil, err
	}
	db, err := gorm.Open(postgres.Open(dsn), &gorm.Config{
		Logger:         logger.Default.LogMode(logger.Warn),
		TranslateError: true,
	})
	if err != nil {
		return nil, err
	}
	sqlDB, err := db.DB()
	if err != nil {
		return nil, err
	}
	// 连接池参数：上限 50 防止压垮 PG max_connections，保持 10 个空闲连接免去频繁握手，30 分钟轮换避免网络陈旧连接。
	sqlDB.SetMaxOpenConns(50)
	sqlDB.SetMaxIdleConns(10)
	sqlDB.SetConnMaxLifetime(30 * time.Minute)
	return db, nil
}

// Migrate 幂等执行全部业务实体表迁移，并将 GORM 生成的 uniq_barrier 索引升格为表级命名约束。
func Migrate(db *gorm.DB) error {
	if err := db.AutoMigrate(&Supplier{}, &Part{}, &Inventory{}, &Order{}, &OrderDetail{}, &Barrier{}, &User{}); err != nil {
		return err
	}
	// 兼容性关键点：dtmcli 在 PostgreSQL 模式下生成的 SQL 为 "ON CONFLICT ON CONSTRAINT uniq_barrier DO NOTHING"。
	// 然而 GORM 的 `uniqueIndex:uniq_barrier` 标签在 PG 中默认只创建普通唯一索引（pg_class relkind='i'），
	// 不会在 pg_constraint 中注册同名约束，直接运行会报 SQL 错误。此处通过幂等 DO 块将索引显式绑定为表约束。
	return db.Exec(`
		DO $$
		BEGIN
			IF NOT EXISTS (
				SELECT 1 FROM pg_constraint
				WHERE conname = 'uniq_barrier' AND conrelid = 'barriers'::regclass
			) THEN
				IF EXISTS (
					SELECT 1 FROM pg_class
					WHERE relname = 'uniq_barrier' AND relkind = 'i' AND pg_table_is_visible(oid)
				) THEN
					ALTER TABLE barriers ADD CONSTRAINT uniq_barrier UNIQUE USING INDEX uniq_barrier;
				ELSE
					ALTER TABLE barriers ADD CONSTRAINT uniq_barrier UNIQUE (trans_type, gid, branch_id, op, barrier_id);
				END IF;
			END IF;
		END $$;
	`).Error
}

// Page 定义面向分页查询接口的统一响应分页包裹结构。
type Page struct {
	Records any   `json:"records"` // 当前页数据记录切片
	Total   int64 `json:"total"`   // 符合条件的记录总数
	Current int   `json:"current"` // 当前页码（从 1 开始）
	Size    int   `json:"size"`    // 每页条数
	Pages   int64 `json:"pages"`   // 向上取整后的总页数
}

// pageOf 根据总数与分页参数构造规范化的 Page 结果。
func pageOf(current, size int, total int64, records any) Page {
	if current < 1 {
		current = 1
	}
	if size < 1 {
		size = 10
	}
	pages := int64(0)
	if size > 0 {
		pages = (total + int64(size) - 1) / int64(size)
	}
	return Page{Records: records, Total: total, Current: current, Size: size, Pages: pages}
}

// clampPage 将前端或 Agent 传入的页码与页大小钳制在安全区间（页码 >= 1，每页 1~100 条），防超大分页拖垮查询。
func clampPage(current, size int) (int, int) {
	if current < 1 {
		current = 1
	}
	if size < 1 {
		size = 10
	}
	if size > 100 {
		size = 100
	}
	return current, size
}

// likeReplacer 转义 LIKE 查询模式中的通配符与反斜杠，避免用户输入 "%" 或 "_" 引发全表扫。
var likeReplacer = strings.NewReplacer(`\`, `\\`, `%`, `\%`, `_`, `\_`)

// like 构造两端通配且经过安全转义的模糊查询字符串。
func like(s string) string { return "%" + likeReplacer.Replace(s) + "%" }

// Service 是 ERP 领域核心服务结构体，持有共享且并发安全的 GORM 数据库连接池。
type Service struct{ DB *gorm.DB }

// New 构造并返回一个绑定了数据库连接池的 Service 实例。
func New(db *gorm.DB) *Service { return &Service{DB: db} }

// partView 将 Part 数据库模型转换为小驼峰字段名映射，与 MCP/前端 JSON 契约对齐。
func (s *Service) partView(p Part) map[string]any {
	return map[string]any{
		"id": p.ID, "partCode": p.PartCode, "name": p.Name, "model": p.Model,
		"specification": p.Specification, "unit": p.Unit,
		"purchasePrice": p.PurchasePrice, "suggestedRetailPrice": p.SuggestedRetailPrice,
		"stockWarningValue": p.StockWarningValue, "supplierId": p.SupplierID,
		"category": p.Category, "description": p.Description,
	}
}

// supplierView 将 Supplier 数据库模型转换为标准 JSON 响应视图。
func (s *Service) supplierView(v Supplier) map[string]any {
	return map[string]any{
		"id": v.ID, "supplierCode": v.SupplierCode, "name": v.Name,
		"contactPerson": v.ContactPerson, "phone": v.Phone, "email": v.Email,
		"address": v.Address, "creditRating": v.CreditRating, "status": v.Status,
	}
}

// loadPart 按主键读取零件主记录。
func (s *Service) loadPart(id int64) (Part, error) {
	var p Part
	err := s.DB.First(&p, id).Error
	return p, err
}

// GetPart 查询单个零件详情并返回统一视图映射；不存在时返回 gorm.ErrRecordNotFound (映射 404)。
func (s *Service) GetPart(id int64) (map[string]any, error) {
	p, err := s.loadPart(id)
	if err != nil {
		return nil, err
	}
	return s.partView(p), nil
}

// SearchParts 按零件名称执行转义后的安全模糊检索，结果按 ID 升序排列。
func (s *Service) SearchParts(name string) ([]map[string]any, error) {
	var rows []Part
	err := s.DB.Where("name LIKE ?", like(name)).Order("id").Find(&rows).Error
	out := make([]map[string]any, 0, len(rows))
	for _, p := range rows {
		out = append(out, s.partView(p))
	}
	return out, err
}

// PartsBySupplier 查询绑定到指定供应商 ID 下的所有零件列表。
func (s *Service) PartsBySupplier(supplierID int64) ([]map[string]any, error) {
	var rows []Part
	err := s.DB.Where("supplier_id = ?", supplierID).Order("id").Find(&rows).Error
	out := make([]map[string]any, 0, len(rows))
	for _, p := range rows {
		out = append(out, s.partView(p))
	}
	return out, err
}

// PartQuery 封装零件分页检索的可选筛选条件（名称模糊匹配、分类精确匹配、供应商 ID）。
type PartQuery struct {
	Current    int    // 当前页码（默认 1）
	Size       int    // 每页条数（默认 10，最大 100）
	Name       string // 零件名称关键词
	Category   string // 零件分类精确过滤
	SupplierID *int64 // 可选供应商主键筛选
}

// PageParts 执行多条件过滤与分页查询零件清单，先统计总数 Count 再按偏移量读取当页数据。
func (s *Service) PageParts(q PartQuery) (Page, error) {
	q.Current, q.Size = clampPage(q.Current, q.Size)
	tx := s.DB.Model(&Part{})
	if q.Name != "" {
		tx = tx.Where("name LIKE ?", like(q.Name))
	}
	if q.Category != "" {
		tx = tx.Where("category = ?", q.Category)
	}
	if q.SupplierID != nil {
		tx = tx.Where("supplier_id = ?", *q.SupplierID)
	}
	var total int64
	if err := tx.Count(&total).Error; err != nil {
		return Page{}, err
	}
	var rows []Part
	err := tx.Order("id").Offset((q.Current - 1) * q.Size).Limit(q.Size).Find(&rows).Error
	out := make([]map[string]any, 0, len(rows))
	for _, p := range rows {
		out = append(out, s.partView(p))
	}
	return pageOf(q.Current, q.Size, total, out), err
}

// PartInput 封装新建零件接口的领域入参；HasSupplier 区分“未传 supplierId”与“显式传入非法供应商”。
type PartInput struct {
	PartCode             string
	Name                 string
	PurchasePrice        float64
	Model                string
	Specification        string
	Unit                 string
	SuggestedRetailPrice float64
	StockWarningValue    int
	SupplierID           int64
	Category             string
	Description          string
	HasSupplier          bool
}

// CreatePart 创建新零件主数据。会依次校验必填编码/名称、单价非负、可选关联供应商是否存在，
// 若触发 partCode 唯一索引冲突则转换为领域哨兵错误 errPartCodeExists (业务码 409)。
func (s *Service) CreatePart(in PartInput) (map[string]any, error) {
	if strings.TrimSpace(in.PartCode) == "" || strings.TrimSpace(in.Name) == "" {
		return nil, errVal("partCode and name are required")
	}
	if in.PurchasePrice < 0 {
		return nil, errVal("purchasePrice must be >= 0")
	}
	if in.HasSupplier {
		var n int64
		if err := s.DB.Model(&Supplier{}).Where("id = ?", in.SupplierID).Count(&n).Error; err != nil {
			return nil, err
		}
		if n == 0 {
			return nil, gorm.ErrRecordNotFound
		}
	}
	p := Part{
		PartCode: in.PartCode, Name: in.Name, Model: in.Model, Specification: in.Specification,
		Unit: in.Unit, PurchasePrice: in.PurchasePrice, SuggestedRetailPrice: in.SuggestedRetailPrice,
		StockWarningValue: in.StockWarningValue, SupplierID: in.SupplierID,
		Category: in.Category, Description: in.Description,
	}
	if err := s.DB.Create(&p).Error; err != nil {
		if errors.Is(err, gorm.ErrDuplicatedKey) {
			return nil, errPartCodeExists
		}
		return nil, err
	}
	return s.partView(p), nil
}

// GetSupplier 按主键查询单个供应商档案。
func (s *Service) GetSupplier(id int64) (map[string]any, error) {
	var v Supplier
	if err := s.DB.First(&v, id).Error; err != nil {
		return nil, err
	}
	return s.supplierView(v), nil
}

// SearchSuppliers 按供应商名称执行安全转义后的模糊查询。
func (s *Service) SearchSuppliers(name string) ([]map[string]any, error) {
	var rows []Supplier
	err := s.DB.Where("name LIKE ?", like(name)).Order("id").Find(&rows).Error
	out := make([]map[string]any, 0, len(rows))
	for _, v := range rows {
		out = append(out, s.supplierView(v))
	}
	return out, err
}

// SupplierQuery 封装供应商分页检索条件（名称、启停状态、信用等级）。
type SupplierQuery struct {
	Current      int
	Size         int
	Name         string
	Status       *int
	CreditRating string
}

// PageSuppliers 分页查询符合条件筛选的供应商清单。
func (s *Service) PageSuppliers(q SupplierQuery) (Page, error) {
	q.Current, q.Size = clampPage(q.Current, q.Size)
	tx := s.DB.Model(&Supplier{})
	if q.Name != "" {
		tx = tx.Where("name LIKE ?", like(q.Name))
	}
	if q.Status != nil {
		tx = tx.Where("status = ?", *q.Status)
	}
	if q.CreditRating != "" {
		tx = tx.Where("credit_rating = ?", q.CreditRating)
	}
	var total int64
	if err := tx.Count(&total).Error; err != nil {
		return Page{}, err
	}
	var rows []Supplier
	err := tx.Order("id").Offset((q.Current - 1) * q.Size).Limit(q.Size).Find(&rows).Error
	out := make([]map[string]any, 0, len(rows))
	for _, v := range rows {
		out = append(out, s.supplierView(v))
	}
	return pageOf(q.Current, q.Size, total, out), err
}

// SupplierInput 封装创建供应商所需的表单参数。
type SupplierInput struct {
	SupplierCode  string
	Name          string
	ContactPerson string
	Phone         string
	Email         string
	Address       string
	CreditRating  string
	Status        int
}

// CreateSupplier 注册新供应商，校验必填字段、合作状态枚举 (0/1) 及信用等级白名单 (A/B/C/D 或空)。
func (s *Service) CreateSupplier(in SupplierInput) (map[string]any, error) {
	if strings.TrimSpace(in.SupplierCode) == "" || strings.TrimSpace(in.Name) == "" {
		return nil, errVal("supplierCode and name are required")
	}
	if in.Status != 0 && in.Status != 1 {
		return nil, errVal("status must be 0 or 1")
	}
	switch in.CreditRating {
	case "", "A", "B", "C", "D":
	default:
		return nil, errVal("creditRating must be A/B/C/D")
	}
	v := Supplier{
		SupplierCode: in.SupplierCode, Name: in.Name, ContactPerson: in.ContactPerson,
		Phone: in.Phone, Email: in.Email, Address: in.Address,
		CreditRating: in.CreditRating, Status: in.Status,
	}
	if err := s.DB.Create(&v).Error; err != nil {
		if errors.Is(err, gorm.ErrDuplicatedKey) {
			return nil, errSupplierCodeExists
		}
		return nil, err
	}
	return s.supplierView(v), nil
}

// UpdateSupplierStatus 切换供应商合作状态（0 停用 / 1 启用）。
// 当 Update RowsAffected 为 0 时，二次检查主键是否存在以区分“幂等相同状态”与“记录不存在 (404)”。
func (s *Service) UpdateSupplierStatus(id int64, status int) (map[string]any, error) {
	if status != 0 && status != 1 {
		return nil, errVal("status must be 0 or 1")
	}
	res := s.DB.Model(&Supplier{}).Where("id = ?", id).Update("status", status)
	if res.Error != nil {
		return nil, res.Error
	}
	if res.RowsAffected == 0 {
		var n int64
		if err := s.DB.Model(&Supplier{}).Where("id = ?", id).Count(&n).Error; err != nil {
			return nil, err
		}
		if n == 0 {
			return nil, gorm.ErrRecordNotFound
		}
	}
	return s.GetSupplier(id)
}

// cents 将浮点金额按四舍五入转换为整型“分”，规避 IEEE-754 浮点精度误差导致的订单总额校验失败。
func cents(v float64) int64 { return int64(v*100 + 0.5) }

// Code 将领域/数据库错误映射为 FastMCP 客户端约定读取的 JSON 业务状态码与消息。
// 注意：httpapi 在 write() 中保持外层 HTTP 状态码为 200，避免 FastMCP 二次吞并或包装错误响应体；
// 语义分工：404 查无此单/件，409 并发冲突或库存/状态/编码冲突，400 参数非法，500 未知服务端异常。
func Code(err error) (int, string) {
	if err == nil {
		return 200, ""
	}
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return 404, "not found"
	}
	if errors.Is(err, errSelfApprovalForbidden) {
		return 403, err.Error()
	}
	if errors.Is(err, errInsufficientStock) ||
		errors.Is(err, errIllegalStatusTransition) ||
		errors.Is(err, errPartCodeExists) ||
		errors.Is(err, errSupplierCodeExists) {
		return 409, err.Error()
	}
	var ve ValidationError
	if errors.As(err, &ve) {
		return 400, ve.Msg
	}
	return 500, err.Error()
}

// parseClock 解析日期起止筛选字符串（支持 yyyy-MM-dd 或 yyyy-MM-dd HH:mm:ss）。
// 当仅传入纯日期且作为截止边界（endOfDay=true）时，自动对齐至当日 23:59:59.999999999，防止漏查当天下午订单。
func parseClock(s string, endOfDay bool) (time.Time, error) {
	s = strings.TrimSpace(s)
	if s == "" {
		return time.Time{}, nil
	}
	if len(s) == len("2006-01-02") {
		t, err := time.ParseInLocation("2006-01-02", s, time.Local)
		if err != nil {
			return time.Time{}, err
		}
		if endOfDay {
			t = t.Add(24*time.Hour - time.Nanosecond)
		}
		return t, nil
	}
	return time.ParseInLocation("2006-01-02 15:04:05", s, time.Local)
}

// orderView 将订单主记录与关联明细行组装为与上层 MCP 工具契约一致的小驼峰 JSON 响应映射。
func (s *Service) orderView(o Order, details []OrderDetail) map[string]any {
	lines := make([]map[string]any, 0, len(details))
	for _, d := range details {
		lines = append(lines, map[string]any{
			"id": d.ID, "partId": d.PartID, "quantity": d.Quantity,
			"unitPrice": d.UnitPrice, "remark": d.Remark,
		})
	}
	return map[string]any{
		"id": o.ID, "orderNumber": o.OrderNumber, "totalAmount": o.TotalAmount,
		"status": o.Status, "createdBy": o.CreatedBy, "remark": o.Remark,
		"orderTime": o.OrderTime.Format("2006-01-02 15:04:05"),
		"orderDetail": lines,
	}
}

// loadOrder 按主键查询单个订单及按明细 ID 排序的全部订单明细切片。
func (s *Service) loadOrder(id int64) (Order, []OrderDetail, error) {
	var o Order
	if err := s.DB.First(&o, id).Error; err != nil {
		return Order{}, nil, err
	}
	var details []OrderDetail
	if err := s.DB.Where("order_id = ?", o.ID).Order("id").Find(&details).Error; err != nil {
		return Order{}, nil, err
	}
	return o, details, nil
}
