// 【模块定位】
// command.go 实现 ERP 核心交易写操作与关联统计查询，重点保障三项并发不变量：
//  1. 采购下单幂等防重：通过 dtmcli.Call 将订单编号作为屏障 gid 与明细写入原子提交；
//  2. 订单状态机严格单步推进（0->1->2->3->4）与并发 CAS 校验；
//  3. 库存扣减通过 PostgreSQL 单条原子条件 UPDATE (current_quantity >= need) 彻底杜绝超卖，
//     并配合外部传入的 requestID 作为 DTM 屏障键防止网络超时重发导致双扣。
package erp

import (
	"errors"
	"strings"
	"time"

	"gorm.io/gorm"
)

// DetailInput 表示订单创建或更新请求中的单行采购明细输入。
type DetailInput struct {
	PartID    int64
	Quantity  int
	UnitPrice float64
	Remark    string
}

// OrderInput 表示采购订单的创建或修改请求载荷。
type OrderInput struct {
	OrderNumber string
	TotalAmount *float64
	CreatedBy   string
	Remark      string
	Details     []DetailInput
}

// validateOrderDetails 校验订单明细非空、各行零件 ID 与数量/单价合法，并比对服务端精确“分”汇总与前端传入 totalAmount。
func (s *Service) validateOrderDetails(details []DetailInput, totalAmount *float64) (float64, error) {
	if len(details) == 0 {
		return 0, errVal("orderDetail is required")
	}
	sum := 0.0
	for _, d := range details {
		if d.PartID <= 0 || d.Quantity < 1 || d.UnitPrice < 0 {
			return 0, errVal("each detail needs partId, quantity >= 1 and unitPrice >= 0")
		}
		var n int64
		if err := s.DB.Model(&Part{}).Where("id = ?", d.PartID).Count(&n).Error; err != nil {
			return 0, err
		}
		if n == 0 {
			return 0, errVal("part not found")
		}
		sum += float64(d.Quantity) * d.UnitPrice
	}
	// 使用整数分比对，避免 0.1+0.2 等二进制浮点舍入误差误拒绝合法订单。
	if totalAmount != nil && cents(*totalAmount) != cents(sum) {
		return 0, errVal("totalAmount does not match detail lines")
	}
	return sum, nil
}

// parseDateRange 解析开始和结束日期时间区间文本。
func parseDateRange(startText, endText string) (time.Time, time.Time, error) {
	start, err := parseClock(startText, false)
	if err != nil {
		return time.Time{}, time.Time{}, errVal("startDate format is yyyy-MM-dd or yyyy-MM-dd HH:mm:ss")
	}
	end, err := parseClock(endText, true)
	if err != nil {
		return time.Time{}, time.Time{}, errVal("endDate format is yyyy-MM-dd or yyyy-MM-dd HH:mm:ss")
	}
	return start, end, nil
}

// CreateOrder 创建采购订单及其明细行。
// 第二个返回值 bool 为 true 表示该 orderNumber 已被 DTM 屏障识别为幂等重放，未产生重复建单。
func (s *Service) CreateOrder(in OrderInput) (map[string]any, bool, error) {
	if strings.TrimSpace(in.OrderNumber) == "" {
		return nil, false, errVal("orderNumber is required")
	}
	sum, err := s.validateOrderDetails(in.Details, in.TotalAmount)
	if err != nil {
		return nil, false, err
	}

	idempotent := false
	// 将订单编号 orderNumber 作为全局屏障标识 gid：同一单号重试或并发撞单会落入同一个 Saga 分支被幂等拦截。
	err = Call(s.DB, "saga", in.OrderNumber, "01", "action", func(tx *gorm.DB) error {
		o := Order{
			OrderNumber: in.OrderNumber,
			TotalAmount: sum,
			Status:      0,
			CreatedBy:   strings.TrimSpace(in.CreatedBy),
			Remark:      in.Remark,
			OrderTime:   time.Now(),
		}
		if err := tx.Create(&o).Error; err != nil {
			return err
		}
		lines := make([]OrderDetail, 0, len(in.Details))
		for _, d := range in.Details {
			lines = append(lines, OrderDetail{
				OrderID: o.ID, PartID: d.PartID, Quantity: d.Quantity,
				UnitPrice: d.UnitPrice, Remark: d.Remark,
			})
		}
		return tx.Create(&lines).Error
	})
	if errors.Is(err, errDuplicate) {
		idempotent = true
		err = nil
	}
	if err != nil {
		return nil, false, err
	}
	var o Order
	if err := s.DB.Where("order_number = ?", in.OrderNumber).First(&o).Error; err != nil {
		return nil, false, err
	}
	_, details, err := s.loadOrder(o.ID)
	if err != nil {
		return nil, false, err
	}
	return s.orderView(o, details), idempotent, nil
}

// UpdateOrder 修改仍处于“待审核 (status=0)”状态的采购订单备注与明细行。
// 更新时在 SQL 条件中附带 AND status = 0 实现乐观并发校验，防止审核放行的瞬间仍被篡改明细。
func (s *Service) UpdateOrder(id int64, in OrderInput) (map[string]any, error) {
	o, _, err := s.loadOrder(id)
	if err != nil {
		return nil, err
	}
	if o.Status != 0 {
		return nil, errVal("only a pending order can be edited")
	}
	sum, err := s.validateOrderDetails(in.Details, nil)
	if err != nil {
		return nil, err
	}
	err = s.DB.Transaction(func(tx *gorm.DB) error {
		res := tx.Model(&Order{}).Where("id = ? AND status = 0", id).Updates(map[string]any{
			"remark": in.Remark, "total_amount": sum,
		})
		if res.Error != nil {
			return res.Error
		}
		if res.RowsAffected != 1 {
			var current Order
			if err := tx.Select("id", "status").First(&current, id).Error; err != nil {
				return err
			}
			if current.Status != 0 {
				return errVal("only a pending order can be edited")
			}
		}
		if err := tx.Where("order_id = ?", id).Delete(&OrderDetail{}).Error; err != nil {
			return err
		}
		lines := make([]OrderDetail, 0, len(in.Details))
		for _, d := range in.Details {
			lines = append(lines, OrderDetail{
				OrderID: id, PartID: d.PartID, Quantity: d.Quantity,
				UnitPrice: d.UnitPrice, Remark: d.Remark,
			})
		}
		return tx.Create(&lines).Error
	})
	if err != nil {
		return nil, err
	}
	o, details, err := s.loadOrder(id)
	if err != nil {
		return nil, err
	}
	return s.orderView(o, details), nil
}

// nextStatus 判断订单状态转换是否合法：允许幂等停留在当前状态，或严格向前推进一步。
// 状态机定义：0 待审核 → 1 已审核 → 2 已发货 → 3 已收货 → 4 已完成。
func nextStatus(from, to int) bool {
	if from == to {
		return true
	}
	return map[int]int{0: 1, 1: 2, 2: 3, 3: 4}[from] == to
}

// UpdateOrderStatus 推进订单状态机（基于当前状态作为 CAS 条件，防止并发推进跳过状态）。
// 可选传入 actorUserID（审批人 user_id）；当审批（0->1）时若 created_by == actorUserID，返回 403 SoD 拒绝。
func (s *Service) UpdateOrderStatus(id int64, status int, actorUserID ...string) (map[string]any, error) {
	if status < 0 || status > 4 {
		return nil, errVal("status must be 0..4")
	}
	actor := ""
	if len(actorUserID) > 0 {
		actor = strings.TrimSpace(actorUserID[0])
	}
	err := s.DB.Transaction(func(tx *gorm.DB) error {
		var o Order
		if err := tx.First(&o, id).Error; err != nil {
			return err
		}
		if status == 1 && o.Status == 0 && actor != "" && o.CreatedBy != "" && o.CreatedBy == actor {
			return errSelfApprovalForbidden
		}
		if !nextStatus(o.Status, status) {
			return errIllegalStatusTransition
		}
		if o.Status == status {
			return nil
		}
		res := tx.Model(&Order{}).Where("id = ? AND status = ?", id, o.Status).Update("status", status)
		if res.Error != nil {
			return res.Error
		}
		if res.RowsAffected != 1 {
			return errIllegalStatusTransition
		}
		return nil
	})
	if err != nil {
		return nil, err
	}
	o, details, err := s.loadOrder(id)
	if err != nil {
		return nil, err
	}
	return s.orderView(o, details), nil
}

// GetOrder 查询单个订单详情及全部关联明细列表。
func (s *Service) GetOrder(id int64) (map[string]any, error) {
	o, details, err := s.loadOrder(id)
	if err != nil {
		return nil, err
	}
	return s.orderView(o, details), nil
}

// OrderQuery 封装采购订单分页查询过滤参数。
type OrderQuery struct {
	Current     int    // 页码（从 1 开始）
	Size        int    // 每页条数
	OrderNumber string // 订单号关键词（模糊匹配）
	Status      *int   // 可选订单状态精确过滤 (0~4)
	Start       string // 下单起始日期时间
	End         string // 下单截止日期时间
}

// PageOrders 执行订单多条件筛选、分页与明细组装（按主键倒序返回最新订单）。
func (s *Service) PageOrders(q OrderQuery) (Page, error) {
	q.Current, q.Size = clampPage(q.Current, q.Size)
	tx := s.DB.Model(&Order{})
	if q.OrderNumber != "" {
		tx = tx.Where("order_number LIKE ?", like(q.OrderNumber))
	}
	if q.Status != nil {
		tx = tx.Where("status = ?", *q.Status)
	}
	start, end, err := parseDateRange(q.Start, q.End)
	if err != nil {
		return Page{}, err
	}
	if !start.IsZero() {
		tx = tx.Where("order_time >= ?", start)
	}
	if !end.IsZero() {
		tx = tx.Where("order_time <= ?", end)
	}
	var total int64
	if err := tx.Count(&total).Error; err != nil {
		return Page{}, err
	}
	var rows []Order
	if err := tx.Order("id desc").Offset((q.Current - 1) * q.Size).Limit(q.Size).Find(&rows).Error; err != nil {
		return Page{}, err
	}
	out := make([]map[string]any, 0, len(rows))
	for _, o := range rows {
		_, details, err := s.loadOrder(o.ID)
		if err != nil {
			return Page{}, err
		}
		out = append(out, s.orderView(o, details))
	}
	return pageOf(q.Current, q.Size, total, out), nil
}

// DetailQuery 封装订单明细跨表追溯查询条件（零件名与时间窗）。
type DetailQuery struct {
	PartName string
	Start    string
	End      string
}

// SearchDetails 联表查询订单明细、所属订单、零件信息及关联供应商信用等级，供采购溯源比价分析。
func (s *Service) SearchDetails(q DetailQuery) ([]map[string]any, error) {
	start, end, err := parseDateRange(q.Start, q.End)
	if err != nil {
		return nil, err
	}
	tx := s.DB.Table("order_details AS d").
		Select("d.id, d.part_id, d.quantity, d.unit_price, d.remark, o.id AS order_id, o.order_number, o.status, o.order_time, p.name AS part_name, p.part_code, s.id AS supplier_id, s.name AS supplier_name, s.credit_rating").
		Joins("JOIN orders o ON o.id = d.order_id").
		Joins("JOIN parts p ON p.id = d.part_id").
		Joins("LEFT JOIN suppliers s ON s.id = p.supplier_id")
	if q.PartName != "" {
		tx = tx.Where("p.name LIKE ?", like(q.PartName))
	}
	if !start.IsZero() {
		tx = tx.Where("o.order_time >= ?", start)
	}
	if !end.IsZero() {
		tx = tx.Where("o.order_time <= ?", end)
	}
	var rows []struct {
		ID           int64
		PartID       int64
		Quantity     int
		UnitPrice    float64
		Remark       string
		OrderID      int64
		OrderNumber  string
		Status       int
		OrderTime    time.Time
		PartName     string
		PartCode     string
		SupplierID   *int64
		SupplierName *string
		CreditRating *string
	}
	if err := tx.Order("d.id").Scan(&rows).Error; err != nil {
		return nil, err
	}
	out := make([]map[string]any, 0, len(rows))
	for _, r := range rows {
		item := map[string]any{
			"id": r.ID, "orderId": r.OrderID, "orderNumber": r.OrderNumber,
			"status": r.Status, "orderTime": r.OrderTime.Format("2006-01-02 15:04:05"),
			"partId": r.PartID, "partName": r.PartName, "partCode": r.PartCode,
			"quantity": r.Quantity, "unitPrice": r.UnitPrice, "remark": r.Remark,
		}
		if r.SupplierID != nil {
			item["supplierId"] = *r.SupplierID
		}
		if r.SupplierName != nil {
			item["supplierName"] = *r.SupplierName
		}
		if r.CreditRating != nil {
			item["creditRating"] = *r.CreditRating
		}
		out = append(out, item)
	}
	return out, nil
}

// Statistics 统计指定时间范围内订单总数、采购总金额及各状态计数分布。
func (s *Service) Statistics(startText, endText string) (map[string]any, error) {
	start, end, err := parseDateRange(startText, endText)
	if err != nil {
		return nil, err
	}
	tx := s.DB.Model(&Order{})
	if !start.IsZero() {
		tx = tx.Where("order_time >= ?", start)
	}
	if !end.IsZero() {
		tx = tx.Where("order_time <= ?", end)
	}
	var orders []Order
	if err := tx.Find(&orders).Error; err != nil {
		return nil, err
	}
	total := 0.0
	counts := map[string]int{"0": 0, "1": 0, "2": 0, "3": 0, "4": 0}
	for _, o := range orders {
		total += o.TotalAmount
		key := string(rune('0' + o.Status))
		counts[key]++
	}
	return map[string]any{
		"orderCount": len(orders), "totalAmount": total, "statusCount": counts,
	}, nil
}

// inventoryView 将库存记录与关联零件详情拼装为统一响应视图。
func (s *Service) inventoryView(inv Inventory, p Part) map[string]any {
	return map[string]any{
		"id": inv.ID, "partId": inv.PartID,
		"currentQuantity": inv.CurrentQuantity, "safetyStock": inv.SafetyStock,
		"warehouseLocation": inv.WarehouseLocation, "partDetail": s.partView(p),
	}
}

// Warning 查询所有低于安全库存阈值（current_quantity < safety_stock）的预警清单。
func (s *Service) Warning() ([]map[string]any, error) {
	var rows []Inventory
	if err := s.DB.Where("current_quantity < safety_stock").Order("id").Find(&rows).Error; err != nil {
		return nil, err
	}
	return s.attachParts(rows)
}

// InventoryQuery 封装库存台账分页过滤条件（零件名称模糊子查询、库位精确过滤）。
type InventoryQuery struct {
	Current           int
	Size              int
	PartName          string
	WarehouseLocation string
}

// PageInventory 分页检索库存台账并挂载对应零件档案详情。
func (s *Service) PageInventory(q InventoryQuery) (Page, error) {
	q.Current, q.Size = clampPage(q.Current, q.Size)
	tx := s.DB.Model(&Inventory{})
	if q.PartName != "" {
		tx = tx.Where("part_id IN (?)", s.DB.Model(&Part{}).Select("id").Where("name LIKE ?", like(q.PartName)))
	}
	if q.WarehouseLocation != "" {
		tx = tx.Where("warehouse_location = ?", q.WarehouseLocation)
	}
	var total int64
	if err := tx.Count(&total).Error; err != nil {
		return Page{}, err
	}
	var rows []Inventory
	if err := tx.Order("inventories.id").Offset((q.Current - 1) * q.Size).Limit(q.Size).Find(&rows).Error; err != nil {
		return Page{}, err
	}
	out, err := s.attachParts(rows)
	return pageOf(q.Current, q.Size, total, out), err
}

func (s *Service) attachParts(rows []Inventory) ([]map[string]any, error) {
	out := make([]map[string]any, 0, len(rows))
	for _, inv := range rows {
		var p Part
		if err := s.DB.First(&p, inv.PartID).Error; err != nil {
			return nil, err
		}
		out = append(out, s.inventoryView(inv, p))
	}
	return out, nil
}

// Check 执行全库盘点汇总，计算总 SKU 数、低库存预警数及基于采购单价的库存总货值。
func (s *Service) Check() (map[string]any, error) {
	var rows []Inventory
	if err := s.DB.Find(&rows).Error; err != nil {
		return nil, err
	}
	warn := 0
	value := 0.0
	for _, inv := range rows {
		if inv.CurrentQuantity < inv.SafetyStock {
			warn++
		}
		var p Part
		if err := s.DB.First(&p, inv.PartID).Error; err != nil {
			return nil, err
		}
		value += float64(inv.CurrentQuantity) * p.PurchasePrice
	}
	return map[string]any{"skuCount": len(rows), "warningCount": warn, "totalValue": value}, nil
}

// GetInventory 按库存主键 ID 查询单条台账及所属零件信息。
func (s *Service) GetInventory(id int64) (map[string]any, error) {
	var inv Inventory
	if err := s.DB.First(&inv, id).Error; err != nil {
		return nil, err
	}
	var p Part
	if err := s.DB.First(&p, inv.PartID).Error; err != nil {
		return nil, err
	}
	return s.inventoryView(inv, p), nil
}

// ChangeStock 执行库存增减（delta > 0 为入库，delta < 0 为出库）。
// 并发防超卖设计：出库操作采用单条原子条件 UPDATE（WHERE part_id = ? AND current_quantity >= ?），
// 依赖数据库行锁在引擎内部原子完成“余额校验 + 扣减”，彻底规避“先查后写”引起的并发负库存；
// 幂等防重放设计：当调用方提供 requestID 时，以 "stock:" + requestID 作为 DTM 子事务屏障 gid，
// 保障同一工具调用超时重发或多次投递至多生效一次。
func (s *Service) ChangeStock(partID int64, delta int, location, requestID string) (map[string]any, error) {
	if partID <= 0 || delta == 0 {
		return nil, errVal("partId and a non-zero quantity are required")
	}
	var part Part
	if err := s.DB.First(&part, partID).Error; err != nil {
		return nil, err
	}
	apply := func(tx *gorm.DB) error {
		var inv Inventory
		err := tx.Where("part_id = ?", partID).First(&inv).Error
		if errors.Is(err, gorm.ErrRecordNotFound) {
			if delta < 0 {
				return errInsufficientStock
			}
			inv = Inventory{
				PartID: partID, CurrentQuantity: 0, SafetyStock: part.StockWarningValue,
				WarehouseLocation: location,
			}
			if inv.WarehouseLocation == "" {
				inv.WarehouseLocation = "试验台库-A"
			}
			if err := tx.Create(&inv).Error; err != nil {
				return err
			}
		} else if err != nil {
			return err
		}
		if delta < 0 {
			need := -delta
			res := tx.Exec(
				`UPDATE inventories SET current_quantity = current_quantity - ? WHERE part_id = ? AND current_quantity >= ?`,
				need, partID, need,
			)
			if res.Error != nil {
				return res.Error
			}
			if res.RowsAffected != 1 {
				return errInsufficientStock
			}
			return nil
		}
		updates := map[string]any{"current_quantity": gorm.Expr("current_quantity + ?", delta)}
		if location != "" {
			updates["warehouse_location"] = location
		}
		return tx.Model(&Inventory{}).Where("part_id = ?", partID).Updates(updates).Error
	}
	var err error
	if requestID == "" {
		err = s.DB.Transaction(apply)
	} else {
		gid := "stock:" + requestID
		err = Call(s.DB, "saga", gid, "01", "action", apply)
	}
	if errors.Is(err, errDuplicate) {
		err = nil
	}
	if err != nil {
		return nil, err
	}
	var inv Inventory
	if err := s.DB.Where("part_id = ?", partID).First(&inv).Error; err != nil {
		return nil, err
	}
	return s.inventoryView(inv, part), nil
}
