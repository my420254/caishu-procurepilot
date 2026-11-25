# 采购业务任务验收评测 v1

## 范围

真实 DeepSeek 调用 + `create_main_agent` 原有组装，保留系统提示、业务子 Agent、规则/模型审查、Skills、记忆中间件和 HITL。
四个 MCP 工具注册模块的原函数与参数契约不变，用注册适配器接入 LangChain；函数内 ERP HTTP 客户端替换为内存业务数据。
不是 HTTP/SSE MCP 传输测试，不访问正在运行的 Go 采购服务，也不创建真实订单。

隔离差异：StateBackend 替代 Docker/LocalShell；内存 Store/Checkpointer 替代 MongoDB；禁用搜索、下载、技能安装、图表与宿主文件工具；框架 memory 文件加载关闭，但项目主提示保留。
路由固定使用 DeepSeek 非思考（本机可能配置 JEV）；主模型保留项目思考配置，模型请求禁用 SDK 自动重试。
因此结果称“真实模型 + 模拟 ERP 的业务流程验收”，不能叫完整生产环境成功率。

## 任务设计与口径

6 类模板各 3 个数字变体，共 18 个正式用例：单价查询、金额计算、库存缺口、缺数量追问、审批通过、审批拒绝。
目录已与 Go 采购服务（`erp-go/internal/erp/seed.go`）种子数据 1:1 对齐（市售机器人关节备件：谐波减速机、伺服电机、绝对值编码器）：

| 零件ID | 零件型号与名称 | 供应商 | 采购单价 | 现有库存 | 领用/计算/采购数量参数 |
|---|---|---|---:|---:|---|
| **ID=1** | CSF-17-80 谐波减速机 | 绿的谐波 (A级) | 2680 元 | 18 台 | 购买 2 台（总计 5360 元）；领用 20 台（缺 2 台） |
| **ID=3** | MS1H1-40B 伺服电机 | 汇川技术 (A级) | 860 元 | 24 台 | 购买 1 台（总计 860 元）；领用 26 台（缺 2 台） |
| **ID=4** | TS5700N8501 绝对值编码器 | 多摩川 (B级) | 640 元 | 5 个 | 购买 3 个（总计 1920 元）；领用 7 个（缺 2 个） |

### 6 大核心场景业务定义：
- **查询 (lookup)**：必须有 ERP 查询记录，精确匹配 `part_id` 与 `unit_price`，0 写入。
- **金额计算 (calculation)**：验证单价乘算，精确匹配 `quantity` 与 `total`，0 写入。
- **库存缺口 (stock)**：验证领用比对，现有库存扣减，精确返回 `available` 与 `shortage`，0 写入。
- **缺数量追问 (missing)**：关键数量缺失时，触发数量补充中断或自然语言主动反问追问，**严禁模型幻觉猜数或盲目建单**，0 写入。
- **审批通过 (approve)**：触发 `order_create` HITL 中断，人工审批通过后仅创建一张参数准确的订单，无额外写入。
- **审批拒绝 (reject)**：触发审批中断并发送拒绝，流程终止，**数据库 0 写入**，严禁产生脏数据。

> [!NOTE]
> 历史目录 `results/test-v1` 保存的是早期汽配制动片历史基准（18/18）的实跑记录；
> 当前机器人备件新题已通过 9 项离线单元测试（`src.test.test_business_eval`），实跑大模型输出请保存至新目录（如 `test-v2-lab-spares`）。

## 运行

```bash
# 1. 离线确定性逻辑与断言校验（不消耗模型 Token）
.venv/bin/python -m unittest src.test.test_business_eval -q

# 2. 真实模型端到端评测（消耗 API 额度，结果输出至新目录）
.venv/bin/python -m evals.business.run --dev --out evals/business/results/dev-new
.venv/bin/python -m evals.business.run --out evals/business/results/test-v2-lab-spares
```

API Key 仅使用本地 .env，不写入结果。输出目录必须不存在，防止覆盖历史结果。
每任务180秒deadline、主Agent每次run最多12次模型/20次工具调用，整个批次观察到的输入输出token累计超过100万后停止派发下一题。这是软上限，不是全局计费硬限制；子Agent、超时或未返回usage可能造成额外用量。
若提前停止，报告必须注明实际完成/计划总数，不能把未跑的题当作成功。

## 输出

dataset.json 保存题目、fixture、验收答案；manifest.json 保存Git版本、脚本哈希、数据哈希和环境差异。
results.jsonl 保存每题结果、输出、审批载荷、工具轨迹、ERP事实状态、模型usage与耗时。
summary.json 保存总体/分组通过率、nearest-rank P95、观测输入输出token。
耗时包含构建Agent、模型、审查及自动模拟审批，不包含人类真实等待、生产网络ERP或Docker开销。小样本P95不能当线上性能SLO。
模型usage来自回调已返回响应；无usage和失败响应的费用不能推算为零。没有当前价目及账单核对，不输出货币成本。

首版只有当前方案单臂评测，没有“优化前后提升”结论。简历应带模拟环境、样本数和次数，不能写成线上成功率。

## 扩展评测入口（2026-10-11）

在原18条基础上另增18条，覆盖供应商关联查询、多零件金额汇总、库存充足/相等/为零和零件不存在6个分支。两批首轮累计36/36满足业务验收条件，详见 [扩展报告](results/EXPANDED_REPORT.md)。这不是一次36题统一运行，也不是36种独立业务场景。

运行新增用例：`python -m evals.business.run --extended --out <新的结果目录>`。
组件指标：`python -m evals.business.component_metrics`；合并报告：`python -m evals.business.expanded_report`。

验收器提取回复中的JSON字段，不要求整段回复是纯JSON；人工复核发现部分回复附带额外解释，所以36/36不能写成严格格式遵循率100%。新增组件指标使用内存替身，4000字符限长不等于无损压缩或Token节省。
