// 【模块定位】
// seed.go 负责在数据库首次启动或创建隔离测试 Schema 时，幂等地写入试验台演示用基础物料数据。

package erp

import "gorm.io/gorm"

// Seed 幂等地向数据库初始化试验台公开演示目录（供应商、零件与初始库存）。
// 数据围绕机器人关节核心物料构建：谐波减速机、伺服电机与绝对值编码器。
// 其中特意将腰关节备件 LCS-25-100 的初始库存设为 1（低于安全库存 2），以便开箱即可触发库存预警接口测试。
// 当检测到 suppliers 表已有任意记录时直接跳过返回 nil，确保服务重复启动时安全幂等。
func Seed(db *gorm.DB) error {
	// 1. 幂等守卫：只要供应商表非空即说明库内已初始化过演示数据，避免重复插入触发唯一键冲突。
	var n int64
	if err := db.Model(&Supplier{}).Count(&n).Error; err != nil {
		return err
	}
	if n > 0 {
		return nil
	}

	// 2. 写入首批合作供应商并构建 SupplierCode -> 自增 ID 映射，供后续零件关联外键。
	suppliers := []Supplier{
		{SupplierCode: "LDXB", Name: "绿的谐波", ContactPerson: "周宁", Phone: "0512-68001201", Email: "sales@leaderdrive.example", Address: "苏州工业园区", CreditRating: "A", Status: 1},
		{SupplierCode: "INOVANCE", Name: "汇川技术", ContactPerson: "陈工", Phone: "0755-86001202", Email: "motor@inovance.example", Address: "深圳市龙华区", CreditRating: "A", Status: 1},
		{SupplierCode: "TAMAGAWA", Name: "多摩川", ContactPerson: "林川", Phone: "021-68001203", Email: "encoder@tamagawa.example", Address: "上海市浦东新区", CreditRating: "B", Status: 1},
	}
	if err := db.Create(&suppliers).Error; err != nil {
		return err
	}
	byCode := map[string]int64{}
	for _, s := range suppliers {
		byCode[s.SupplierCode] = s.ID
	}

	// 3. 写入核心零件目录并构建 PartCode -> Part 映射，供下方同步安全库存与库位使用。
	parts := []Part{
		{PartCode: "CSF-17-80", Name: "谐波减速机", Model: "CSF-17-80", Specification: "减速比80 额定扭矩24N·m", Unit: "台", PurchasePrice: 2680, SuggestedRetailPrice: 3200, StockWarningValue: 4, SupplierID: byCode["LDXB"], Category: "传动", Description: "机器人关节用谐波减速机"},
		{PartCode: "LCS-25-100", Name: "谐波减速机", Model: "LCS-25-100", Specification: "减速比100 中空轴", Unit: "台", PurchasePrice: 4150, SuggestedRetailPrice: 4980, StockWarningValue: 2, SupplierID: byCode["LDXB"], Category: "传动", Description: "试验台腰关节备件，当前低于安全库存"},
		{PartCode: "MS1H1-40B", Name: "伺服电机", Model: "MS1H1-40B30CB", Specification: "400W 3000rpm 23bit", Unit: "台", PurchasePrice: 860, SuggestedRetailPrice: 1120, StockWarningValue: 6, SupplierID: byCode["INOVANCE"], Category: "驱动", Description: "关节驱动伺服电机"},
		{PartCode: "TS5700N8501", Name: "绝对值编码器", Model: "TS5700N8501", Specification: "23bit 绝对式", Unit: "个", PurchasePrice: 640, SuggestedRetailPrice: 820, StockWarningValue: 5, SupplierID: byCode["TAMAGAWA"], Category: "传感", Description: "伺服电机尾部编码器"},
	}
	if err := db.Create(&parts).Error; err != nil {
		return err
	}
	byPart := map[string]Part{}
	for _, p := range parts {
		byPart[p.PartCode] = p
	}

	// 4. 初始化各零件的库位与库存数量，其中 LCS-25-100 初始仅 1 台（低于阈值 2），用于演示低库存告警。
	type stock struct {
		code string
		qty  int
		loc  string
	}
	rows := []stock{
		{"CSF-17-80", 18, "试验台库-A"},
		{"LCS-25-100", 1, "试验台库-A"},
		{"MS1H1-40B", 24, "试验台库-B"},
		{"TS5700N8501", 5, "试验台库-B"},
	}
	inv := make([]Inventory, 0, len(rows))
	for _, row := range rows {
		p := byPart[row.code]
		inv = append(inv, Inventory{
			PartID:            p.ID,
			CurrentQuantity:   row.qty,
			SafetyStock:       p.StockWarningValue,
			WarehouseLocation: row.loc,
		})
	}
	return db.Create(&inv).Error
}
