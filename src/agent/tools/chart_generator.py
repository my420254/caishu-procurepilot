"""
图表生成工具（Harness — 沙箱内安全执行）
26种图表类型合并为单一工具，在 Docker 沙箱内执行 matplotlib 生成 PNG。

核心设计（Harness 思想）：
- 所有图表必须在 Docker 沙箱内生成（/workspace/charts/）
- 用户需要下载时，通过 download_sandbox_file 工具从沙箱提取到本地
- 沙箱不可用时返回错误，不降级到宿主机执行
"""
import json
from datetime import datetime
from langchain_core.tools import tool

from ..log_utils import agent_logger
from ..backends.sandbox_holder import get_sandbox

CHART_TYPES = [
    "bar", "horizontal_bar", "stacked_bar", "grouped_bar",
    "line", "multi_line", "area", "stacked_area",
    "pie", "donut",
    "scatter", "bubble",
    "histogram", "box_plot", "violin",
    "heatmap", "treemap",
    "radar", "polar",
    "waterfall", "funnel",
    "gauge", "kpi_card",
    "candlestick", "ohlc",
    "sankey",
]

CHART_SCRIPT = r'''
import json
import sys
import warnings
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.path import Path as MplPath
from matplotlib import font_manager
import numpy as np

# 探测容器内真实已安装的中文字体，避免在 Linux 下停留在不存在的 SimHei 上导致中文变豆腐块
_available_fonts = {f.name for f in font_manager.fontManager.ttflist}
_preferred = [
    'WenQuanYi Micro Hei',
    'WenQuanYi Zen Hei',
    'Noto Sans CJK SC',
    'SimHei',
    'Microsoft YaHei',
    'DejaVu Sans',
]
_chosen_fonts = [name for name in _preferred if name in _available_fonts]
if not _chosen_fonts:
    _chosen_fonts = ['DejaVu Sans']
plt.rcParams['font.sans-serif'] = _chosen_fonts
plt.rcParams['axes.unicode_minus'] = False

params_path = sys.argv[1]
with open(params_path, 'r', encoding='utf-8') as f:
    params = json.load(f)

chart_type = params["chart_type"]
data = params["data"]
title = params["title"]
output_path = params["output_path"]
x_field = params.get("x_field", "label")
y_field = params.get("y_field", "value")
series_field = params.get("series_field", "")


def _ordered_unique(seq):
    return list(dict.fromkeys(seq))


def _num(val, field_name="value"):
    if val is None or isinstance(val, bool):
        raise ValueError(f"字段 {field_name} 缺失或非数值: {val!r}")
    return float(val)


def _squarify_rects(values, x, y, w, h):
    """递归二分矩形树图布局，零第三方依赖。"""
    items = [(idx, max(float(v), 0.0)) for idx, v in enumerate(values) if float(v) > 0]
    total = sum(v for _, v in items)
    if total <= 0:
        raise ValueError("treemap 数据总和必须大于 0")
    out = []

    def _split(sub_items, rx, ry, rw, rh):
        if len(sub_items) == 1:
            out.append((sub_items[0][0], rx, ry, rw, rh))
            return
        sub_total = sum(v for _, v in sub_items)
        acc = 0.0
        split_idx = 1
        for i, (_, v) in enumerate(sub_items[:-1], start=1):
            acc += v
            split_idx = i
            if acc >= sub_total * 0.5:
                break
        left = sub_items[:split_idx]
        right = sub_items[split_idx:]
        ratio = sum(v for _, v in left) / sub_total
        if rw >= rh:
            lw = rw * ratio
            _split(left, rx, ry, lw, rh)
            _split(right, rx + lw, ry, rw - lw, rh)
        else:
            lh = rh * ratio
            _split(left, rx, ry, rw, lh)
            _split(right, rx, ry + lh, rw, rh - lh)

    _split(sorted(items, key=lambda it: it[1], reverse=True), x, y, w, h)
    return out


fig = plt.figure(figsize=(12, 8))
ax = None

try:
    if chart_type == "bar":
        ax = fig.add_subplot(111)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        values = [_num(item.get(y_field), y_field) for item in data]
        bars = ax.bar(labels, values, color='#2563EB', edgecolor='white')
        ax.bar_label(bars, fmt='%.1f', fontsize=9)
        ax.tick_params(axis='x', rotation=30)

    elif chart_type == "horizontal_bar":
        ax = fig.add_subplot(111)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        values = [_num(item.get(y_field), y_field) for item in data]
        bars = ax.barh(labels, values, color='#2563EB', edgecolor='white')
        ax.bar_label(bars, fmt='%.1f', padding=4, fontsize=9)

    elif chart_type == "grouped_bar":
        ax = fig.add_subplot(111)
        if series_field:
            series_names = _ordered_unique(str(item.get(series_field, "")) for item in data)
            x_labels = _ordered_unique(str(item.get(x_field, "")) for item in data)
            x_pos = np.arange(len(x_labels))
            width = 0.8 / max(len(series_names), 1)
            colors = plt.cm.Set2(np.linspace(0, 1, max(len(series_names), 2)))
            for idx, series in enumerate(series_names):
                vals = [
                    _num(next((item.get(y_field, 0) for item in data
                               if str(item.get(x_field, "")) == xl and str(item.get(series_field, "")) == series), 0), y_field)
                    for xl in x_labels
                ]
                ax.bar(x_pos + idx * width, vals, width, label=series, color=colors[idx])
            ax.set_xticks(x_pos + width * (len(series_names) - 1) / 2)
            ax.set_xticklabels(x_labels, rotation=25, ha='right')
            ax.legend()
        else:
            labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
            values = [_num(item.get(y_field), y_field) for item in data]
            ax.bar(labels, values, color='#2563EB', edgecolor='white')

    elif chart_type == "stacked_bar":
        ax = fig.add_subplot(111)
        if series_field:
            series_names = _ordered_unique(str(item.get(series_field, "")) for item in data)
            x_labels = _ordered_unique(str(item.get(x_field, "")) for item in data)
            x_pos = np.arange(len(x_labels))
            bottom = np.zeros(len(x_labels))
            colors = plt.cm.Set2(np.linspace(0, 1, max(len(series_names), 2)))
            for idx, series in enumerate(series_names):
                vals = [
                    _num(next((item.get(y_field, 0) for item in data
                               if str(item.get(x_field, "")) == xl and str(item.get(series_field, "")) == series), 0), y_field)
                    for xl in x_labels
                ]
                ax.bar(x_pos, vals, bottom=bottom, label=series, color=colors[idx])
                bottom += np.array(vals)
            ax.set_xticks(x_pos)
            ax.set_xticklabels(x_labels, rotation=25, ha='right')
            ax.legend()
        else:
            labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
            values = [_num(item.get(y_field), y_field) for item in data]
            ax.bar(labels, values, color='#2563EB')

    elif chart_type in ("line", "multi_line"):
        ax = fig.add_subplot(111)
        if series_field:
            series_names = _ordered_unique(str(item.get(series_field, "")) for item in data)
            for series in series_names:
                series_data = [item for item in data if str(item.get(series_field, "")) == series]
                labels = [str(item.get(x_field, str(i))) for i, item in enumerate(series_data)]
                values = [_num(item.get(y_field), y_field) for item in series_data]
                ax.plot(labels, values, marker='o', linewidth=2, label=series)
            ax.legend()
        else:
            labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
            values = [_num(item.get(y_field), y_field) for item in data]
            ax.plot(labels, values, marker='o', color='#2563EB', linewidth=2)
        ax.tick_params(axis='x', rotation=25)

    elif chart_type == "area":
        ax = fig.add_subplot(111)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        values = [_num(item.get(y_field), y_field) for item in data]
        ax.fill_between(range(len(labels)), values, alpha=0.3, color='#2563EB')
        ax.plot(range(len(labels)), values, color='#2563EB', linewidth=2)
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(labels, rotation=25, ha='right')

    elif chart_type == "stacked_area":
        ax = fig.add_subplot(111)
        if series_field:
            series_names = _ordered_unique(str(item.get(series_field, "")) for item in data)
            x_labels = _ordered_unique(str(item.get(x_field, "")) for item in data)
            ys = []
            for series in series_names:
                ys.append([
                    _num(next((item.get(y_field, 0) for item in data
                               if str(item.get(x_field, "")) == xl and str(item.get(series_field, "")) == series), 0), y_field)
                    for xl in x_labels
                ])
            ax.stackplot(range(len(x_labels)), ys, labels=series_names, alpha=0.75)
            ax.set_xticks(range(len(x_labels)))
            ax.set_xticklabels(x_labels, rotation=25, ha='right')
            ax.legend(loc='upper left')
        else:
            labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
            values = [_num(item.get(y_field), y_field) for item in data]
            ax.stackplot(range(len(labels)), [values], alpha=0.6, color=['#2563EB'])
            ax.set_xticks(range(len(labels)))
            ax.set_xticklabels(labels, rotation=25, ha='right')

    elif chart_type == "pie":
        ax = fig.add_subplot(111)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        values = [_num(item.get(y_field), y_field) for item in data]
        ax.pie(values, labels=labels, autopct='%1.1f%%', startangle=90,
               colors=plt.cm.Set3(np.linspace(0, 1, max(len(labels), 3))))
        ax.axis('equal')

    elif chart_type == "donut":
        ax = fig.add_subplot(111)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        values = [_num(item.get(y_field), y_field) for item in data]
        ax.pie(values, labels=labels, autopct='%1.1f%%', startangle=90,
               pctdistance=0.82, colors=plt.cm.Set3(np.linspace(0, 1, max(len(labels), 3))))
        ax.add_artist(plt.Circle((0, 0), 0.62, fc='white'))
        ax.axis('equal')

    elif chart_type == "scatter":
        ax = fig.add_subplot(111)
        x = [_num(item.get("x", item.get(x_field)), "x") for item in data]
        y = [_num(item.get("y", item.get(y_field)), "y") for item in data]
        ax.scatter(x, y, color='#2563EB', alpha=0.75, s=75, edgecolors='white')
        ax.grid(True, linestyle='--', alpha=0.35)

    elif chart_type == "bubble":
        ax = fig.add_subplot(111)
        x = [_num(item.get("x", item.get(x_field)), "x") for item in data]
        y = [_num(item.get("y", item.get(y_field)), "y") for item in data]
        s = [max(_num(item.get("size", item.get("z", 120)), "size"), 20.0) for item in data]
        ax.scatter(x, y, s=s, color='#2563EB', alpha=0.55, edgecolors='#1E40AF')
        ax.grid(True, linestyle='--', alpha=0.35)

    elif chart_type == "histogram":
        ax = fig.add_subplot(111)
        values = [_num(item.get(y_field, item.get("value")), y_field) for item in data]
        bins = min(15, max(5, len(values) // 2))
        ax.hist(values, bins=bins, color='#2563EB', alpha=0.78, edgecolor='white')

    elif chart_type == "box_plot":
        ax = fig.add_subplot(111)
        if any("values" in item and isinstance(item["values"], list) for item in data):
            labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
            groups = [[_num(v, "values") for v in item["values"]] for item in data]
        else:
            groups_map = {}
            for item in data:
                k = str(item.get(x_field, "默认"))
                groups_map.setdefault(k, []).append(_num(item.get(y_field), y_field))
            labels = list(groups_map.keys())
            groups = list(groups_map.values())
        ax.boxplot(groups, tick_labels=labels, patch_artist=True,
                   boxprops=dict(facecolor='#93C5FD', color='#1D4ED8'),
                   medianprops=dict(color='#DC2626', linewidth=2))
        ax.tick_params(axis='x', rotation=25)

    elif chart_type == "violin":
        ax = fig.add_subplot(111)
        if any("values" in item and isinstance(item["values"], list) for item in data):
            labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
            groups = [[_num(v, "values") for v in item["values"]] for item in data]
        else:
            groups_map = {}
            for item in data:
                k = str(item.get(x_field, "默认"))
                groups_map.setdefault(k, []).append(_num(item.get(y_field), y_field))
            labels = list(groups_map.keys())
            groups = list(groups_map.values())
        for g in groups:
            if len(g) < 2:
                raise ValueError("violin 图表每组至少需要 2 个数值样本")
        parts = ax.violinplot(groups, showmeans=True, showmedians=True)
        for pc in parts['bodies']:
            pc.set_facecolor('#60A5FA')
            pc.set_alpha(0.65)
        ax.set_xticks(range(1, len(labels) + 1))
        ax.set_xticklabels(labels, rotation=25, ha='right')

    elif chart_type == "heatmap":
        ax = fig.add_subplot(111)
        if series_field and all(series_field in item for item in data):
            x_labels = _ordered_unique(str(item.get(x_field, "")) for item in data)
            y_labels = _ordered_unique(str(item.get(series_field, "")) for item in data)
            matrix = np.zeros((len(y_labels), len(x_labels)))
            for yi, yl in enumerate(y_labels):
                for xi, xl in enumerate(x_labels):
                    val = next((item.get(y_field, 0) for item in data
                                if str(item.get(x_field, "")) == xl and str(item.get(series_field, "")) == yl), 0)
                    matrix[yi, xi] = _num(val, y_field)
            im = ax.imshow(matrix, cmap='YlOrRd', aspect='auto')
            ax.set_xticks(range(len(x_labels)))
            ax.set_xticklabels(x_labels, rotation=25, ha='right')
            ax.set_yticks(range(len(y_labels)))
            ax.set_yticklabels(y_labels)
            for yi in range(len(y_labels)):
                for xi in range(len(x_labels)):
                    ax.text(xi, yi, f"{matrix[yi, xi]:.1f}", ha='center', va='center', color='#111827', fontsize=9)
            plt.colorbar(im, ax=ax)
        else:
            values = [_num(item.get(y_field), y_field) for item in data]
            n = int(len(values) ** 0.5) or 1
            matrix = np.array(values[:n * n]).reshape(n, n)
            im = ax.imshow(matrix, cmap='YlOrRd', aspect='auto')
            plt.colorbar(im, ax=ax)

    elif chart_type == "treemap":
        ax = fig.add_subplot(111)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        values = [_num(item.get(y_field), y_field) for item in data]
        total = sum(values)
        rects = _squarify_rects(values, 0.0, 0.0, 100.0, 100.0)
        colors = plt.cm.Set3(np.linspace(0, 1, max(len(data), 3)))
        for idx, rx, ry, rw, rh in rects:
            rect = patches.Rectangle((rx, ry), rw, rh, facecolor=colors[idx], edgecolor='white', linewidth=2)
            ax.add_patch(rect)
            pct = values[idx] / total * 100.0
            ax.text(rx + rw / 2, ry + rh / 2, f"{labels[idx]}\n{values[idx]:,.0f} ({pct:.1f}%)",
                    ha='center', va='center', fontsize=10, fontweight='bold', color='#1F2937')
        ax.set_xlim(0, 100)
        ax.set_ylim(0, 100)
        ax.axis('off')

    elif chart_type == "radar":
        ax = fig.add_subplot(111, polar=True)
        if series_field and any(series_field in item for item in data):
            dims = _ordered_unique(str(item.get(x_field, "")) for item in data)
            series_names = _ordered_unique(str(item.get(series_field, "")) for item in data)
            angles = np.linspace(0, 2 * np.pi, len(dims), endpoint=False).tolist()
            angles_closed = angles + angles[:1]
            for s_name in series_names:
                vals = [
                    _num(next((item.get(y_field, 0) for item in data
                               if str(item.get(x_field, "")) == d and str(item.get(series_field, "")) == s_name), 0), y_field)
                    for d in dims
                ]
                vals_closed = vals + vals[:1]
                ax.plot(angles_closed, vals_closed, 'o-', linewidth=2, label=s_name)
                ax.fill(angles_closed, vals_closed, alpha=0.18)
            ax.set_xticks(angles)
            ax.set_xticklabels(dims)
            ax.legend(loc='upper right', bbox_to_anchor=(1.2, 1.1))
        else:
            labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
            values = [_num(item.get(y_field), y_field) for item in data]
            angles = np.linspace(0, 2 * np.pi, len(labels), endpoint=False).tolist()
            ax.plot(angles + angles[:1], values + values[:1], 'o-', color='#2563EB', linewidth=2)
            ax.fill(angles + angles[:1], values + values[:1], alpha=0.25, color='#2563EB')
            ax.set_xticks(angles)
            ax.set_xticklabels(labels)

    elif chart_type == "polar":
        ax = fig.add_subplot(111, polar=True)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        values = [_num(item.get(y_field), y_field) for item in data]
        n = len(labels)
        angles = np.linspace(0, 2 * np.pi, n, endpoint=False)
        width = 2 * np.pi / max(n, 1) * 0.85
        colors = plt.cm.viridis(np.linspace(0.2, 0.9, max(n, 2)))
        ax.bar(angles, values, width=width, color=colors, alpha=0.85, edgecolor='white')
        ax.set_xticks(angles)
        ax.set_xticklabels(labels)

    elif chart_type == "waterfall":
        ax = fig.add_subplot(111)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        values = [_num(item.get(y_field), y_field) for item in data]
        cumulative = 0.0
        colors_list, bottoms = [], []
        for v in values:
            bottoms.append(cumulative if v >= 0 else cumulative + v)
            colors_list.append('#22C55E' if v >= 0 else '#EF4444')
            cumulative += v
        bars = ax.bar(labels, [abs(v) for v in values], bottom=bottoms, color=colors_list, edgecolor='white')
        ax.bar_label(bars, labels=[f"{v:+.0f}" for v in values], fontsize=9)
        ax.tick_params(axis='x', rotation=25)

    elif chart_type == "funnel":
        ax = fig.add_subplot(111)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        values = [_num(item.get(y_field), y_field) for item in data]
        max_val = max(values) if values else 1.0
        y_pos = np.arange(len(labels))[::-1]
        colors = plt.cm.Blues(np.linspace(0.45, 0.9, max(len(labels), 2)))
        for idx, (lbl, val, yp) in enumerate(zip(labels, values, y_pos)):
            left = (max_val - val) / 2.0
            ax.barh(yp, val, left=left, height=0.65, color=colors[idx], edgecolor='white')
            pct = (val / max_val * 100.0) if max_val > 0 else 0.0
            ax.text(max_val / 2.0, yp, f"{lbl}: {val:g} ({pct:.1f}%)",
                    ha='center', va='center', color='white' if idx >= len(labels) // 2 else '#111827', fontweight='bold')
        ax.set_yticks([])
        ax.set_xlim(0, max_val * 1.05)
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        ax.spines['left'].set_visible(False)

    elif chart_type == "gauge":
        ax = fig.add_subplot(111)
        item = data[0]
        val = _num(item.get(y_field, item.get("value")), y_field)
        target = _num(item.get("target", 100), "target")
        lbl = str(item.get(x_field, "达成率"))
        ratio = max(0.0, min(1.0, val / target if target > 0 else 0.0))
        # 背景三段色弧（红/黄/绿，180° -> 0°）
        ax.add_patch(patches.Wedge((0, 0), 1.0, 120, 180, width=0.25, facecolor='#EF4444', alpha=0.85))
        ax.add_patch(patches.Wedge((0, 0), 1.0, 60, 120, width=0.25, facecolor='#F59E0B', alpha=0.85))
        ax.add_patch(patches.Wedge((0, 0), 1.0, 0, 60, width=0.25, facecolor='#22C55E', alpha=0.85))
        angle_rad = np.deg2rad(180.0 * (1.0 - ratio))
        ax.plot([0, 0.78 * np.cos(angle_rad)], [0, 0.78 * np.sin(angle_rad)], color='#1E293B', linewidth=4)
        ax.add_patch(patches.Circle((0, 0), 0.06, facecolor='#1E293B'))
        ax.text(0, -0.22, f"{lbl}: {val:g} / {target:g} ({ratio * 100:.1f}%)", ha='center', va='center', fontsize=14, fontweight='bold')
        ax.set_xlim(-1.15, 1.15)
        ax.set_ylim(-0.4, 1.15)
        ax.set_aspect('equal')
        ax.axis('off')

    elif chart_type == "kpi_card":
        ax = fig.add_subplot(111)
        n = len(data)
        cols = min(3, n)
        rows_cnt = (n + cols - 1) // cols
        ax.set_xlim(0, cols)
        ax.set_ylim(0, rows_cnt)
        for idx, item in enumerate(data):
            r = rows_cnt - 1 - (idx // cols)
            c = idx % cols
            card = patches.FancyBboxPatch((c + 0.08, r + 0.1), 0.84, 0.8,
                                          boxstyle="round,pad=0.03,rounding_size=0.06",
                                          facecolor='#F8FAFC', edgecolor='#CBD5E1', linewidth=1.5)
            ax.add_patch(card)
            lbl = str(item.get(x_field, f"指标 {idx + 1}"))
            val = _num(item.get(y_field, item.get("value")), y_field)
            unit = str(item.get("unit", ""))
            delta = str(item.get("delta", ""))
            ax.text(c + 0.5, r + 0.72, lbl, ha='center', va='center', fontsize=12, color='#475569', fontweight='bold')
            ax.text(c + 0.5, r + 0.45, f"{val:,.2f}{unit}" if val % 1 else f"{int(val):,}{unit}",
                    ha='center', va='center', fontsize=18, color='#1E40AF', fontweight='bold')
            if delta:
                delta_color = '#DC2626' if delta.startswith('-') else '#16A34A'
                ax.text(c + 0.5, r + 0.22, f"环比 {delta}", ha='center', va='center', fontsize=10, color=delta_color)
        ax.axis('off')

    elif chart_type in ("candlestick", "ohlc"):
        ax = fig.add_subplot(111)
        labels = [str(item.get(x_field, str(i))) for i, item in enumerate(data)]
        for idx, item in enumerate(data):
            op = _num(item.get("open"), "open")
            hi = _num(item.get("high"), "high")
            lo = _num(item.get("low"), "low")
            cl = _num(item.get("close"), "close")
            color = '#EF4444' if cl >= op else '#22C55E'
            ax.vlines(idx, lo, hi, color=color, linewidth=1.8)
            if chart_type == "candlestick":
                body_bottom = min(op, cl)
                body_height = max(abs(cl - op), (hi - lo) * 0.02 or 0.5)
                ax.add_patch(patches.Rectangle((idx - 0.25, body_bottom), 0.5, body_height, facecolor=color, edgecolor=color))
            else:
                ax.hlines(op, idx - 0.25, idx, color=color, linewidth=2.2)
                ax.hlines(cl, idx, idx + 0.25, color=color, linewidth=2.2)
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(labels, rotation=20)
        ax.set_xlim(-0.6, len(labels) - 0.4)
        ax.grid(True, linestyle='--', alpha=0.35)

    elif chart_type == "sankey":
        ax = fig.add_subplot(111)
        flows = [(str(item["source"]), str(item["target"]), _num(item["value"], "value")) for item in data]
        sources = {s for s, _, _ in flows}
        targets = {t for _, t, _ in flows}
        left_nodes = _ordered_unique([s for s, _, _ in flows if s not in targets]) or _ordered_unique([s for s, _, _ in flows])
        right_nodes = _ordered_unique([t for _, t, _ in flows if t not in sources]) or _ordered_unique([t for _, t, _ in flows])
        mid_nodes = _ordered_unique([n for n in [t for _, t, _ in flows] if n in sources and n not in left_nodes and n not in right_nodes])
        layers = [l for l in (left_nodes, mid_nodes, right_nodes) if l]
        node_pos = {}
        node_totals = {}
        for s, t, v in flows:
            node_totals[s] = node_totals.get(s, 0.0) + v
            node_totals[t] = max(node_totals.get(t, 0.0), v)
        for li, layer in enumerate(layers):
            x_coord = li / max(len(layers) - 1, 1)
            ys = np.linspace(0.85, 0.15, len(layer)) if len(layer) > 1 else [0.5]
            for node, y_coord in zip(layer, ys):
                node_pos[node] = (x_coord, float(y_coord))
                ax.add_patch(patches.FancyBboxPatch((x_coord - 0.06, y_coord - 0.06), 0.12, 0.12,
                                                    boxstyle="round,pad=0.01", facecolor='#1E40AF', edgecolor='white'))
                ax.text(x_coord, y_coord, node, ha='center', va='center', color='white', fontsize=9, fontweight='bold')
        max_v = max(v for _, _, v in flows) or 1.0
        for s, t, v in flows:
            x0, y0 = node_pos[s]
            x1, y1 = node_pos[t]
            lw = 2.0 + 12.0 * (v / max_v)
            verts = [(x0 + 0.06, y0), ((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1), (x1 - 0.06, y1)]
            codes = [MplPath.MOVETO, MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4]
            ax.add_patch(patches.PathPatch(MplPath(verts, codes), facecolor='none', edgecolor='#60A5FA', lw=lw, alpha=0.55))
        ax.set_xlim(-0.15, 1.15)
        ax.set_ylim(0.0, 1.0)
        ax.axis('off')

    else:
        raise ValueError(f"不支持的图表类型: {chart_type}")

    if ax is not None:
        ax.set_title(title, fontsize=14, fontweight='bold', pad=15)
    else:
        fig.suptitle(title, fontsize=14, fontweight='bold')

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        plt.tight_layout()
        plt.savefig(output_path, dpi=150, bbox_inches='tight', facecolor='white')
        plt.close(fig)
        for w in caught:
            if "Glyph" in str(w.message):
                print(f"FONT_WARNING: {w.message}", file=sys.stderr)

    print(f"OK:{output_path}")

except Exception as e:
    plt.close('all')
    print(f"CHART_ERROR: {e}", file=sys.stderr)
    sys.exit(1)
'''


@tool
def generate_chart(
    chart_type: str,
    data: str,
    title: str = "数据图表",
    x_field: str = "label",
    y_field: str = "value",
    series_field: str = "",
) -> str:
    """在沙箱中生成数据可视化图表（支持26种类型）。

    图表在 Docker 沙箱中安全生成，不会写入宿主机文件系统。
    如需下载到本地，请调用 download_sandbox_file 工具。

    Args:
        chart_type: 图表类型。支持: bar(柱状图), horizontal_bar(横向柱状图),
            stacked_bar(堆叠柱状图), grouped_bar(分组柱状图),
            line(折线图), multi_line(多折线), area(面积图), stacked_area(堆叠面积图),
            pie(饼图), donut(环形图), scatter(散点图), bubble(气泡图),
            histogram(直方图), box_plot(箱线图), violin(小提琴图),
            heatmap(热力图), treemap(矩形树图), radar(雷达图), polar(极坐标图),
            waterfall(瀑布图), funnel(漏斗图), gauge(仪表盘),
            candlestick(K线图), ohlc(OHLC图), sankey(桑基图), kpi_card(KPI卡片)
        data: 数据JSON字符串。格式: [{"label":"名称","value":数值}, ...]
            分组图: [{"supplier":"绿的谐波","price":2680,"part":"谐波减速机"}, ...]
            散点图: [{"x":10,"y":20}, ...]
        title: 图表标题
        x_field: X轴/分类字段名（默认"label"）
        y_field: Y轴/数值字段名（默认"value"）
        series_field: 系列/分组字段名（分组图/多线图时使用，如"supplier"）

    Returns:
        图表沙箱路径，或错误信息
    """
    if chart_type not in CHART_TYPES:
        return f"不支持的图表类型: {chart_type}。支持: {', '.join(CHART_TYPES[:10])}... 共{len(CHART_TYPES)}种"

    try:
        data_list = json.loads(data) if isinstance(data, str) else data
        if not isinstance(data_list, list) or len(data_list) == 0:
            return "错误: data 必须是非空 JSON 列表"
    except json.JSONDecodeError as e:
        return f"数据格式错误: {e}。data 必须是有效的 JSON 列表。"

    sandbox = get_sandbox()
    if sandbox is None:
        return "错误: 沙箱不可用。请确保 Docker 沙箱容器已启动。"

    # 沙箱内路径
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_title = "".join(c if c.isalnum() or c in "-_" else "_" for c in title[:20])
    output_name = f"chart_{chart_type}_{safe_title}_{timestamp}.png"
    charts_dir = "/workspace/charts"
    output_path = f"{charts_dir}/{output_name}"
    params_filename = f"_params_{timestamp}.json"
    script_filename = f"_chart_script_{timestamp}.py"
    params_path = f"{charts_dir}/{params_filename}"
    script_path = f"{charts_dir}/{script_filename}"

    # 构建执行参数
    params = {
        "chart_type": chart_type,
        "data": data_list,
        "title": title,
        "output_path": output_path,
        "x_field": x_field,
        "y_field": y_field,
        "series_field": series_field,
    }

    try:
        # 确保目录存在
        sandbox.execute(f"mkdir -p {charts_dir}")

        # 写入脚本和参数到沙箱
        sandbox.write_file(params_path, json.dumps(params, ensure_ascii=False))
        sandbox.write_file(script_path, CHART_SCRIPT)

        # 首次使用该沙箱时校验预打包镜像中的绘图依赖（禁止运行时联网 pip install）；同容器后续调用缓存跳过
        if not getattr(sandbox, "_chart_pkg_checked", False):
            pkg_check = sandbox.execute("python3 -c 'import matplotlib, numpy'", timeout=10)
            if pkg_check.exit_code != 0:
                return (
                    "错误: 沙箱镜像缺少 matplotlib/numpy，请使用 Dockerfile.sandbox "
                    "构建预打包镜像 (docker build -f Dockerfile.sandbox -t erp-sandbox:latest .)"
                )
            try:
                setattr(sandbox, "_chart_pkg_checked", True)
            except Exception:
                pass

        # 在沙箱内执行图表生成
        result = sandbox.execute(f"python {script_path} {params_path}", timeout=30)

        # 清理临时文件
        sandbox.execute(f"rm -f {params_path} {script_path} 2>/dev/null || true")

        # 检查输出是否成功（严禁吞错返回 OK）
        if result.exit_code == 0 and "OK:" in result.output and "FONT_WARNING:" not in result.output:
            # 验证文件存在
            if sandbox.file_exists(output_path):
                file_size = len(sandbox.read_file_bytes(output_path))
                agent_logger.info(
                    f"Chart generated in sandbox: {output_path} ({file_size} bytes)"
                )
                return (
                    f"✅ 图表已生成!\n"
                    f"标题: {title}\n"
                    f"类型: {chart_type}\n"
                    f"数据点: {len(data_list)}\n"
                    f"文件大小: {file_size / 1024:.1f} KB\n"
                    f"沙箱路径: {output_path}\n"
                    f"\n"
                    f"💡 如需下载到本地，请使用 download_sandbox_file 工具，"
                    f"传入沙箱路径: {output_path}"
                )
            else:
                return f"图表生成后文件未找到: {output_path}"
        else:
            error_msg = result.output[:500] if result.output else "未知错误"
            return f"图表生成失败: {error_msg}"

    except Exception as e:
        agent_logger.error(f"Chart generation error: {e}")
        return f"图表生成异常: {str(e)}"
