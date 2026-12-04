---
name: procurement-analysis
description: 跨表关联与沙箱 Python 精算规程。多表聚合、帕累托 ABC 分类与按需制图参考。
when_to_use: 需要跨供应商/物料/库存/订单多表关联汇总、计算精准占比/方差或用户明确要求画图时调用。
required_tools:
  - generate_chart
---

# 跨表关联与沙箱精算分析规程

## 1. 多表关联逻辑
- 按需串行或并发采集 `supplier_*`、`part_*`、`inventory_*`、`order_*` 实体，以 `partId`、`supplierId`、`orderId` 为主键做精确关联，保留原始主键与中文名称映射。

## 2. 沙箱精算红线（防心算幻觉）
- 当待聚合样本超过 5 行，或涉及**帕累托 ABC 分类（累计金额 80%/15%/5%）、HHI 供应集中度（$\sum s_i^2$）、加权平均单价与同比/环比波动**时：
  - 将查询结果写入 `/workspace/data/` 并使用沙箱 `execute` 运行 Python (`pandas`) 脚本完成精确运算，确保各分项占比之和严格等于 100%。
- **严禁心算编造汇总百分比或虚构缺失列**。

## 3. 按需可视化契约
- **仅当用户明确要求画图/可视化时**，先调用 `read_skill_resource(skill_id="builtin/procurement-analysis/SKILL.md", path="references/chart_params.md")` 核对 26 种 `CHART_TYPES` 的字段要求，再调用 `generate_chart`；
- 用户未要求图表时，绝不调用 `generate_chart`，直接以核心结论与结构化 Markdown 表格交付。
