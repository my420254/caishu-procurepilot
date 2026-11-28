// 【模块定位】
// seed_demo.go 在基础试验台种子（Seed，锁死前 4 个核心零件 ID 1..4 供单测与既有评测集复用）之上，
// 为正式启动的仿真靶机幂等补齐企业员工认证账号（users）与多品类、跨月度真实感供应链业务数据，
// 同时提供标准库 PBKDF2-HMAC-SHA256 密码验签供外部 SSO/登录契约调用。

package erp

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	mathrand "math/rand"
	"strconv"
	"strings"
	"time"

	"gorm.io/gorm"
)

var (
	ErrInvalidCredentials = errors.New("invalid username or password")
	ErrAccountDisabled    = errors.New("account is disabled")
)

func pbkdf2SHA256(password, salt []byte, iter, keyLen int) []byte {
	numBlocks := (keyLen + sha256.Size - 1) / sha256.Size
	dk := make([]byte, 0, numBlocks*sha256.Size)
	var blockBuf [4]byte
	for block := 1; block <= numBlocks; block++ {
		mac := hmac.New(sha256.New, password)
		mac.Write(salt)
		binary.BigEndian.PutUint32(blockBuf[:], uint32(block))
		mac.Write(blockBuf[:])
		u := mac.Sum(nil)
		out := make([]byte, len(u))
		copy(out, u)
		for i := 2; i <= iter; i++ {
			mac.Reset()
			mac.Write(u)
			u = mac.Sum(u[:0])
			for j := range out {
				out[j] ^= u[j]
			}
		}
		dk = append(dk, out...)
	}
	return dk[:keyLen]
}

func hashPassword(password string) (string, error) {
	var saltRaw [16]byte
	if _, err := rand.Read(saltRaw[:]); err != nil {
		return "", err
	}
	saltHex := hex.EncodeToString(saltRaw[:])
	dk := pbkdf2SHA256([]byte(password), []byte(saltHex), 100000, 32)
	return fmt.Sprintf("pbkdf2_sha256$100000$%s$%s", saltHex, hex.EncodeToString(dk)), nil
}

func verifyPassword(password, stored string) bool {
	parts := strings.Split(stored, "$")
	if len(parts) != 4 || parts[0] != "pbkdf2_sha256" {
		return false
	}
	iter, err := strconv.Atoi(parts[1])
	if err != nil || iter <= 0 || iter > 1000000 {
		return false
	}
	expected, err := hex.DecodeString(parts[3])
	if err != nil || len(expected) == 0 {
		return false
	}
	derived := pbkdf2SHA256([]byte(password), []byte(parts[2]), iter, len(expected))
	return subtle.ConstantTimeCompare(derived, expected) == 1
}

// AuthenticateUser 校验 ERP 员工账号密码，仅返回脱敏后的身份与角色声明。
func (s *Service) AuthenticateUser(username, password string) (map[string]any, error) {
	u := strings.TrimSpace(username)
	if u == "" || password == "" {
		return nil, errVal("username and password are required")
	}
	var user User
	if err := s.DB.Where("username = ?", u).First(&user).Error; err != nil {
		if errors.Is(err, gorm.ErrRecordNotFound) {
			return nil, ErrInvalidCredentials
		}
		return nil, err
	}
	if !user.IsActive {
		return nil, ErrAccountDisabled
	}
	if !verifyPassword(password, user.PasswordHash) {
		return nil, ErrInvalidCredentials
	}
	return map[string]any{
		"userId":   user.Username,
		"username": user.DisplayName,
		"role":     user.Role,
	}, nil
}

// SeedExtendedDemo 幂等初始化演示员工账号与扩展工业供应链数据，严格保留前 4 个基础零件 ID 1..4 不变。
func SeedExtendedDemo(db *gorm.DB) error {
	if err := seedDemoUsers(db); err != nil {
		return err
	}
	return seedExtendedCatalogAndOrders(db)
}

func seedDemoUsers(db *gorm.DB) error {
	accounts := []struct {
		username, display, role, password string
	}{
		{"buyer_zhang", "张敏（采购员）", "buyer", "buyer123"},
		{"approver_chen", "陈明（审批主管）", "approver", "approver123"},
		{"warehouse_li", "李强（库管员）", "warehouse", "warehouse123"},
		{"admin", "系统管理员", "admin", "admin123"},
	}
	for _, acc := range accounts {
		var count int64
		if err := db.Model(&User{}).Where("username = ?", acc.username).Count(&count).Error; err != nil {
			return err
		}
		if count > 0 {
			continue
		}
		h, err := hashPassword(acc.password)
		if err != nil {
			return err
		}
		if err := db.Create(&User{
			Username:     acc.username,
			DisplayName:  acc.display,
			Role:         acc.role,
			PasswordHash: h,
			IsActive:     true,
		}).Error; err != nil {
			return err
		}
	}
	return nil
}

func seedExtendedCatalogAndOrders(db *gorm.DB) error {
	var supCount int64
	if err := db.Model(&Supplier{}).Count(&supCount).Error; err != nil {
		return err
	}
	if supCount > 3 {
		return nil
	}

	extraSuppliers := []Supplier{
		{SupplierCode: "HIWIN", Name: "上银科技", ContactPerson: "张志明", Phone: "0512-66778801", Email: "order@hiwin.example", Address: "苏州市高新区", CreditRating: "A", Status: 1},
		{SupplierCode: "KEYENCE", Name: "基恩士中国", ContactPerson: "刘敏", Phone: "021-50586200", Email: "vision@keyence.example", Address: "上海市浦东新区", CreditRating: "A", Status: 1},
		{SupplierCode: "OMRON", Name: "欧姆龙自动化", ContactPerson: "王海", Phone: "021-50372288", Email: "plc@omron.example", Address: "上海市徐汇区", CreditRating: "A", Status: 1},
		{SupplierCode: "AIRTAC", Name: "亚德客国际", ContactPerson: "吴建国", Phone: "0574-88993311", Email: "pneumatic@airtac.example", Address: "宁波市奉化区", CreditRating: "A", Status: 1},
		{SupplierCode: "NSK", Name: "恩斯克精密", ContactPerson: "赵磊", Phone: "0512-57359900", Email: "bearing@nsk.example", Address: "昆山市经济开发区", CreditRating: "A", Status: 1},
		{SupplierCode: "STEP", Name: "新时达电气", ContactPerson: "孙伟", Phone: "021-69926000", Email: "ctrl@stepelectric.example", Address: "上海市嘉定区", CreditRating: "B", Status: 1},
		{SupplierCode: "WEIDMULLER", Name: "魏德米勒电联接", ContactPerson: "李静", Phone: "021-22195008", Email: "conn@weidmuller.example", Address: "上海市静安区", CreditRating: "B", Status: 1},
		{SupplierCode: "ZHONGCHUANG", Name: "中创精密机加", ContactPerson: "黄强", Phone: "0769-85332100", Email: "cnc@zhongchuang.example", Address: "东莞市长安镇", CreditRating: "B", Status: 1},
		{SupplierCode: "HUAGONG", Name: "华工线缆科技", ContactPerson: "马超", Phone: "0531-88994422", Email: "cable@huagong.example", Address: "济南市高新区", CreditRating: "C", Status: 1},
	}
	if err := db.Create(&extraSuppliers).Error; err != nil {
		return err
	}

	var allSuppliers []Supplier
	if err := db.Find(&allSuppliers).Error; err != nil {
		return err
	}
	supByCode := map[string]int64{}
	for _, s := range allSuppliers {
		supByCode[s.SupplierCode] = s.ID
	}

	type partSeed struct {
		code, name, model, spec, unit string
		pprice, rprice                float64
		warn, qty                     int
		supCode, cat, desc, loc       string
	}
	// 新增零件从 ID=5 开始递增，确保 ID 1..4 永远固定为 CSF-17-80、LCS-25-100、MS1H1-40B、TS5700N8501。
	extraParts := []partSeed{
		{"RV-40E-121", "RV减速机", "RV-40E-121", "减速比121 额定扭矩412N·m", "台", 7850, 9400, 4, 2, "LDXB", "传动", "重载六轴机器人基座减速机", "A区-精密传动库"},
		{"PG-90-10", "精密行星减速机", "PG-90-10-P1", "减速比10 背隙≤3arcmin", "台", 1280, 1650, 8, 15, "LDXB", "传动", "第七轴滑台驱动行星减速机", "A区-精密传动库"},
		{"CRB-11020", "交叉滚子轴承", "RB11020UUCC0", "内径110mm P4级精密", "套", 920, 1220, 10, 22, "NSK", "传动", "关节输出端高刚性交叉滚子轴承", "A区-精密传动库"},
		{"BSH-2005", "精密滚珠丝杠", "R20-05K4-FSC", "导程5mm 有效行程800mm C5级", "根", 1450, 1880, 5, 9, "HIWIN", "传动", "垂直模组精密滚珠丝杠副", "A区-精密传动库"},
		{"HGR-25R", "直线导轨副", "HGR25R-1200-2C", "25系列 长度1200mm 配两滑块", "套", 1120, 1480, 6, 14, "HIWIN", "传动", "高精度重载直线导轨", "A区-精密传动库"},
		{"CPL-35-14", "梅花弹性联轴器", "ROTEX-GS38", "无背隙 孔径14/19mm", "个", 185, 260, 20, 110, "NSK", "传动", "伺服电机输出轴联轴器", "A区-精密传动库"},
		{"MS1H1-75B", "伺服电机", "MS1H1-75B30CB", "750W 3000rpm 23bit抱闸", "台", 1180, 1520, 8, 16, "INOVANCE", "驱动", "肘部关节驱动伺服电机", "B区-电驱与控制库"},
		{"MS1H2-15C", "伺服电机", "MS1H2-15C30CB", "1.5kW 中惯量 23bit绝对值", "台", 2150, 2750, 5, 3, "INOVANCE", "驱动", "底座大臂主驱动伺服电机", "B区-电驱与控制库"},
		{"SV660N-005", "EtherCAT伺服驱动器", "SV660NS5R5I", "1.5kW EtherCAT总线型", "台", 1420, 1850, 8, 19, "INOVANCE", "驱动", "总线型高精度伺服驱动器", "B区-电驱与控制库"},
		{"SV660N-002", "EtherCAT伺服驱动器", "SV660NS2R8I", "400W/750W通用 EtherCAT", "台", 980, 1280, 12, 28, "INOVANCE", "驱动", "中小功率伺服驱动器", "B区-电驱与控制库"},
		{"BLDC-24V-200", "无刷直流电机", "BL57-200W-24V", "24V 200W 内置霍尔", "台", 420, 560, 15, 6, "STEP", "驱动", "AGV轮毂与辅助机构无刷电机", "B区-电驱与控制库"},
		{"OIH48-2500", "增量式编码器", "OIH48-2500P8-L6", "2500P/R 5V差分输出", "个", 360, 480, 15, 32, "TAMAGAWA", "传感", "外部辅助测速编码器", "D区-传感与光学库"},
		{"CV-X300F", "3D工业视觉相机", "CV-X300F-G", "500万像素 GigE彩色面阵", "套", 12800, 15600, 2, 4, "KEYENCE", "传感", "机器人无序抓取视觉定位相机", "D区-传感与光学库"},
		{"LR-TB5000", "激光测距传感器", "LR-TB5000C", "检测距离5m M12接插件", "支", 1950, 2480, 6, 11, "KEYENCE", "传感", "工位物料到位激光测距", "D区-传感与光学库"},
		{"FTS-6AXIS-200", "六维力传感器", "KWR75B-200N", "量程200N/12N·m EtherCAT", "套", 8900, 11200, 3, 0, "KEYENCE", "传感", "末端精密力控装配六维力传感器", "D区-传感与光学库"},
		{"E2E-X5ME1", "电感式接近开关", "E2E-X5ME1-M1", "检测距离5mm NPN常开", "只", 68, 95, 40, 260, "OMRON", "传感", "机械限位原点回归接近开关", "D区-传感与光学库"},
		{"AC802-CTRL", "多轴运动控制器", "AC802-0000", "支持32轴 EtherCAT 1ms周期", "台", 6800, 8500, 3, 7, "STEP", "控制", "机器人主控运动控制单元", "B区-电驱与控制库"},
		{"NX1P2-9024", "PLC主站控制器", "NX1P2-9024DT", "24点I/O 内置EtherCAT", "台", 4600, 5800, 4, 9, "OMRON", "控制", "产线工作站主控PLC", "B区-电驱与控制库"},
		{"G9SE-201", "安全继电器模块", "G9SE-201-DC24", "双通道急停安全回路 SIL3", "个", 540, 720, 10, 18, "OMRON", "控制", "电控柜急停安全监控继电器", "B区-电驱与控制库"},
		{"PRO-ECO-480", "导轨式开关电源", "PRO-ECO-480W-24V", "24VDC 20A 工业宽温", "台", 490, 650, 12, 4, "WEIDMULLER", "控制", "控制柜主24V直流供电电源", "B区-电驱与控制库"},
		{"IE-SW-8TX", "工业以太网交换机", "IE-SW-BL08-8TX", "8口百兆 非网管型导轨式", "台", 760, 980, 6, 15, "WEIDMULLER", "控制", "控制柜内部通讯交换机", "B区-电驱与控制库"},
		{"TP-10-HMI", "工业触摸屏", "TP1000-10.1-ET", "10.1寸 高亮IPS 以太网口", "台", 1680, 2180, 4, 8, "STEP", "控制", "机器人示教盒/工作站HMI", "B区-电驱与控制库"},
		{"STR-BASE-600", "机器人铸铁底座", "HT250-BASE-600", "HT250灰铸铁 退火CNC精加工", "件", 3200, 4100, 3, 6, "ZHONGCHUANG", "结构件", "六轴工业机器人底部固定底座", "C区-结构件大件库"},
		{"STR-ARM-700", "铝合金大臂壳体", "AL6061-ARM-700", "6061-T6 阳极氧化五轴CNC", "件", 2450, 3150, 4, 9, "ZHONGCHUANG", "结构件", "机器人二轴轻量化大臂主体", "C区-结构件大件库"},
		{"STR-WRIST-180", "腕部精加工壳体", "AL7075-WR-180", "7075航空铝 公差±0.01mm", "件", 1380, 1780, 6, 14, "ZHONGCHUANG", "结构件", "机器人五六轴腕部集成壳体", "C区-结构件大件库"},
		{"STR-FLANGE-ISO", "ISO末端工具法兰", "ISO9409-1-50-4-M6", "SUS304不锈钢 表面发黑", "件", 210, 290, 20, 45, "ZHONGCHUANG", "结构件", "标准化末端执行器快换法兰", "C区-结构件大件库"},
		{"STR-CABINET-6U", "工业控制柜体", "IP54-600x800x400", "冷轧钢板2.0mm 静电喷塑", "台", 1520, 1960, 4, 11, "ZHONGCHUANG", "结构件", "标准机器人电控柜机箱", "C区-结构件大件库"},
		{"HFZ2-20D", "气动平行夹爪", "HFZ2-20D-M", "缸径20mm 双作用带磁环", "只", 380, 490, 12, 27, "AIRTAC", "气动与线束", "产线上下料末端气动抓手", "E区-气动与线束库"},
		{"4V210-08", "五口二位电磁阀", "4V210-08-DC24V", "DC24V 接管口径1/4", "只", 75, 110, 30, 190, "AIRTAC", "气动与线束", "夹爪气路换向控制电磁阀", "E区-气动与线束库"},
		{"GFR300-10", "气源三联件", "GFR300-10-F", "过滤精度40μm 带压力表", "套", 165, 230, 15, 34, "AIRTAC", "气动与线束", "压缩空气过滤减压油雾器", "E区-气动与线束库"},
		{"CBL-FLEX-18", "高柔性拖链电缆", "TRVVSP-18x0.5", "耐折弯1000万次 屏蔽PUR护套", "米", 42, 58, 200, 65, "HUAGONG", "气动与线束", "机器人本体内部动态穿线电缆", "E区-气动与线束库"},
		{"HDC-HE-16", "重载航空连接器", "HDC-HE-16-FS", "16芯 16A 500V IP65", "套", 135, 185, 25, 52, "WEIDMULLER", "气动与线束", "电控柜至机器人本体重载插头", "E区-气动与线束库"},
	}

	for _, ps := range extraParts {
		p := Part{
			PartCode: ps.code, Name: ps.name, Model: ps.model, Specification: ps.spec,
			Unit: ps.unit, PurchasePrice: ps.pprice, SuggestedRetailPrice: ps.rprice,
			StockWarningValue: ps.warn, SupplierID: supByCode[ps.supCode],
			Category: ps.cat, Description: ps.desc,
		}
		if err := db.Create(&p).Error; err != nil {
			return err
		}
		if err := db.Create(&Inventory{
			PartID: p.ID, CurrentQuantity: ps.qty, SafetyStock: ps.warn, WarehouseLocation: ps.loc,
		}).Error; err != nil {
			return err
		}
	}

	var orderCount int64
	if err := db.Model(&Order{}).Count(&orderCount).Error; err != nil {
		return err
	}
	if orderCount > 0 {
		return nil
	}

	var allParts []Part
	if err := db.Order("id ASC").Find(&allParts).Error; err != nil {
		return err
	}

	rng := mathrand.New(mathrand.NewSource(20261126))
	monthCounts := []struct{ m, n int }{
		{2, 4}, {3, 7}, {4, 8}, {5, 9}, {6, 12}, {7, 7}, {8, 8}, {9, 9}, {10, 10}, {11, 10},
	}
	buyers := []string{"buyer_zhang", "buyer_li", "buyer_wang", "buyer_zhao"}
	remarks := []string{"常规安全库存补货", "产线扩产二期备料", "客户定制工作站急单采购", "季度框架协议按批下单", "研发试验台备品补充"}
	tz := time.FixedZone("CST", 8*3600)

	for _, mc := range monthCounts {
		maxDay := 28
		if mc.m == 11 {
			maxDay = 26
		}
		for seq := 1; seq <= mc.n; seq++ {
			orderTime := time.Date(2026, time.Month(mc.m), 1+rng.Intn(maxDay), 9+rng.Intn(8), rng.Intn(60), 0, 0, tz)
			status := 4
			if mc.m == 10 && seq > 6 {
				status = 3
			} else if mc.m == 11 {
				status = seq % 5
			}
			itemCount := 2 + rng.Intn(3)
			perm := rng.Perm(len(allParts))[:itemCount]
			var details []OrderDetail
			total := 0.0
			for _, idx := range perm {
				pt := allParts[idx]
				qty := 2 + rng.Intn(8)
				if pt.PurchasePrice >= 5000 {
					qty = 1 + rng.Intn(3)
				} else if pt.PurchasePrice < 200 {
					qty = 20 + rng.Intn(60)
				}
				total += float64(qty) * pt.PurchasePrice
				details = append(details, OrderDetail{
					PartID: pt.ID, Quantity: qty, UnitPrice: pt.PurchasePrice, Remark: pt.Name + "采购明细",
				})
			}
			ord := Order{
				OrderNumber: fmt.Sprintf("PO-2026%02d-%03d", mc.m, seq),
				TotalAmount: total,
				Status:      status,
				CreatedBy:   buyers[rng.Intn(len(buyers))],
				Remark:      remarks[rng.Intn(len(remarks))],
				OrderTime:   orderTime,
			}
			if err := db.Create(&ord).Error; err != nil {
				return err
			}
			for i := range details {
				details[i].OrderID = ord.ID
			}
			if err := db.Create(&details).Error; err != nil {
				return err
			}
		}
	}
	return nil
}
