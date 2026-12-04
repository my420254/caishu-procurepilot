# 图表参数速查表

## `generate_chart` 工具真实参数签名

```text
generate_chart(
  chart_type: str,    # 必须为下方 26 个枚举值之一
  data: str,          # JSON 列表字符串，例如 '[{"label":"绿的谐波","value":2680}]'
  title: str,         # 图表标题
  x_field: str,       # X 轴/分类字段名（默认 "label"）
  y_field: str,       # Y 轴/数值字段名（默认 "value"）
  series_field: str   # 系列/分组字段名（分组/堆叠/多线/热力图等场景使用）
)
```

> 注意：`generate_chart` 自动在断网沙箱 `/workspace/charts/` 下生成带时间戳的 PNG 文件，无需手动传入文件名或路径；导出给用户下载时请配合 `download_sandbox_file(remote_path=...)`。

## 全部 26 种图表类型（与 `CHART_TYPES` 一一对应）

| 类型标识 | 中文名 | 适用场景与特殊字段要求 |
|---------|--------|---------|
| `bar` | 柱状图 | 单维度对比（`x_field`, `y_field`） |
| `horizontal_bar` | 水平条形图 | 排名与库存缺口展示（`x_field`, `y_field`） |
| `grouped_bar` | 分组柱状图 | 多供应商/多物料对比（需传 `series_field`） |
| `stacked_bar` | 堆叠柱状图 | 组成结构对比（需传 `series_field`） |
| `line` | 折线图 | 单系列时间趋势变化 |
| `multi_line` | 多折线图 | 多供应商/多品类趋势对比（需传 `series_field`） |
| `area` | 面积图 | 累积量趋势变化 |
| `stacked_area` | 堆叠面积图 | 多系列累积组成趋势（需传 `series_field`） |
| `pie` | 饼图 | 品类/供应商占比分布 |
| `donut` | 环形图 | 占比分布（中心镂空） |
| `scatter` | 散点图 | 交期与单价相关性（`x`, `y` 或 `x_field`, `y_field`） |
| `bubble` | 气泡图 | 三维关联（`x`, `y`, `size`） |
| `histogram` | 直方图 | 单价或交期频率分布（`value` / `y_field`） |
| `box_plot` | 箱线图 | 价格离散分布（每项可传 `values: [...]` 或按 `x_field` 分组） |
| `violin` | 小提琴图 | 核密度分布对比（每组至少 2 个样本） |
| `heatmap` | 热力图 | 二维矩阵评分（传 `x_field`, `series_field`, `y_field`） |
| `treemap` | 矩形树图 | 采购金额层级面积占比 |
| `radar` | 雷达图 | 供应商多维评分（支持 `series_field` 多家叠加） |
| `polar` | 极坐标图 | 周期性采购频次南丁格尔玫瑰图 |
| `waterfall` | 瀑布图 | 预算增减变动（正数绿色、负数红色） |
| `funnel` | 漏斗图 | 询价 → 报价 → 审单 → 下单转化率 |
| `gauge` | 仪表盘 | 目标达成率（`value` 与可选 `target`，默认 100） |
| `kpi_card` | KPI 卡片 | 多指标核心看板（`label`, `value`, 可选 `unit`, `delta`） |
| `candlestick` | K线图 | 原材料价格波动（每项需 `open`, `high`, `low`, `close`） |
| `ohlc` | OHLC图 | 高低开收竹线图（每项需 `open`, `high`, `low`, `close`） |
| `sankey` | 桑基图 | 预算流向分布（每项需 `source`, `target`, `value`） |

## 常用场景示例

| 采购分析场景 | 推荐 `chart_type` | 参数示例 |
|------------|---------|---------|
| 供应商价格对比 | `grouped_bar` | `x_field="supplier"`, `y_field="price"`, `series_field="part"` |
| 月度采购趋势 | `line` | `x_field="month"`, `y_field="amount"` |
| 库存预警缺口 | `horizontal_bar` | `x_field="part_name"`, `y_field="gap"` |
| 供应商信用分布 | `pie` | `x_field="rating"`, `y_field="count"` |
| 零部件类别占比 | `donut` | `x_field="category"`, `y_field="count"` |
| 供应商综合评估 | `radar` | `x_field="dimension"`, `y_field="score"`, `series_field="supplier"` |
| 采购金额组成 | `treemap` | `x_field="category"`, `y_field="amount"` |

## 数据格式示例

```json
[
  {"supplier": "绿的谐波", "price": 2680, "part": "CSF-17-80"},
  {"supplier": "汇川技术", "price": 860, "part": "MS1H1-40B"},
  {"supplier": "基恩士中国", "price": 8900, "part": "FTS-6AXIS-200"}
]
```

## 注意事项
- 数据中的字段名必须与 `x_field` / `y_field` / `series_field` 精确一致
- 沙箱镜像已预装 `WenQuanYi Micro Hei` 中文字体，中文标题与标签可直接正常渲染
- 所有图表输出在沙箱 `/workspace/charts/` 目录，需用户下载时调用 `download_sandbox_file`
