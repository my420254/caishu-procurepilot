---
name: procurement-analysis
description: 采购分析5步流程 - 供应商/零部件/库存深度数据分析与可视化
scope: procurement
version: 1.0.0
---

# 采购分析操作手册

## 概述
本技能定义了采枢采购分析专家的标准 5 步分析流程，用于对供应商、零部件、库存与订单数据进行深度分析并生成可视化报告。

## 5步分析流程

### Step 1: 数据采集
- 调用 `supplier_search` / `supplier_page` 获取供应商数据
- 调用 `part_search` / `part_page` / `part_by_supplier` 获取零部件数据
- 调用 `inventory_warning` / `inventory_page` / `inventory_check` 获取库存数据
- 调用 `order_search` / `order_page` / `order_statistics` 获取订单数据

### Step 2: 数据清洗与整理
- 在沙箱中使用 `pandas` / Python 整理原始数据
- 处理缺失值、异常值，统一金额与日期格式（`yyyy-MM-dd`）
- 计算衍生指标（均价、占比、同比/环比、方差与交期波动）

### Step 3: 可视化生成
- 调用 `generate_chart` 工具在沙箱 `/workspace/charts/` 生成图表
- 如需查看全部 26 种图表类型精确标识与入参格式，请调用 `read_skill_resource("builtin/procurement/procurement-analysis/SKILL.md", "references/chart_params.md")`
- 常用图表（使用真实 `CHART_TYPES` 枚举名）：
  - 供应商价格对比 → 分组柱状图 (`grouped_bar`)
  - 价格/采购趋势 → 折线图 (`line`) / 多折线 (`multi_line`)
  - 占比分布 → 饼图 (`pie`) / 环形图 (`donut`)
  - 库存缺口对比 → 水平条形图 (`horizontal_bar`)
  - 多维评估 → 雷达图 (`radar`)

### Step 4: 文件导出与报告输出
- 汇总分析结论（Markdown 格式），包含关键数据表格
- 如需生成可下载图片或报告文件，调用 `download_sandbox_file` 提取 `/workspace/charts/` 或 `/workspace/output/` 文件获取 `/api/download/{filename}` 相对链接
- 给出可执行采购建议
