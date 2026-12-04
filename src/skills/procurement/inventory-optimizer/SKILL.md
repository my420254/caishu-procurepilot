---
name: inventory-optimizer
description: 净可用库存与安全补货计算技能。基于现存量、在途采购单与待审核草稿单计算真实补货缺口。
when_to_use: 盘点低库存预警、评估断供风险或计算建议补货量时调用。
required_tools:
  - inventory_warning
  - order_search
---

# 净库存与补货优化规程

## 1. 取数与防幻觉规则
- 调用 `inventory_warning()` 获取低于安全库存的物料明细（`currentQuantity`、`safetyStock`、`partName`、`partCode`）。
- 对需要补货测算的关键物料，调用 `order_search(part_name=...)` 核查在途与未审单据（禁止用仅返回全局汇总的 `order_statistics` 推算单品消耗）。

## 2. 净可用库存与补货缺口公式
$$\text{NetAvailable} = \text{currentQuantity} + Q_{\text{in\_transit}(\text{status}\in\{1,2\})}$$
$$\text{ReorderQty} = \max\bigl(0,\; \text{safetyStock} + Q_{\text{cycle}} - \text{NetAvailable}\bigr)$$
- **在途核销**：`status == 1`（已审核）与 `status == 2`（已发货）属于已锁定在途供给，必须计入 $\text{NetAvailable}$，防止重复请购。
- **草稿去重**：若存在 `status == 0`（待审核）草稿单，单独标注「已有待审请购单 $Q_{\text{draft}}$」，提示审核合并而非另起新单。

## 3. 风险分级输出
- **P0 停产断供**：$\text{currentQuantity} == 0$ 且无在途单，优先标红。
- **P1 缓冲击穿**：$0 < \text{NetAvailable} < \text{safetyStock}$，按缺口占比 $(\text{safetyStock} - \text{NetAvailable}) / \text{safetyStock}$ 降序排列。
- 仅在用户明确要求补货方案或下单建议时给出 `ReorderQty` 建议；否则仅客观呈现净库存与缺口事实。
