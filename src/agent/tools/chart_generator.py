"""图表生成工具（断网沙箱内安全执行，表驱动支持全部 26 种 matplotlib 图表）。"""
from __future__ import annotations

import json
from datetime import datetime

from langchain_core.tools import tool

from ..backends import get_sandbox
from ..log_utils import agent_logger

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
import json, sys, warnings
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.path import Path as MplPath
from matplotlib import font_manager
import numpy as np

_avail = {f.name for f in font_manager.fontManager.ttflist}
_prefs = ['WenQuanYi Micro Hei', 'WenQuanYi Zen Hei', 'Noto Sans CJK SC', 'SimHei', 'Microsoft YaHei', 'DejaVu Sans']
plt.rcParams['font.sans-serif'] = [f for f in _prefs if f in _avail] or ['DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

with open(sys.argv[1], 'r', encoding='utf-8') as f:
    p = json.load(f)

ctype, data, title, output_path = p["chart_type"], p["data"], p["title"], p["output_path"]
xf, yf, sf = p.get("x_field", "label"), p.get("y_field", "value"), p.get("series_field", "")

def _uniq(seq): return list(dict.fromkeys(seq))
def _num(val, name="value"):
    if val is None or isinstance(val, bool): raise ValueError(f"字段 {name} 缺失或非数值: {val!r}")
    return float(val)
def _lv():
    return [str(d.get(xf, str(i))) for i, d in enumerate(data)], [_num(d.get(yf), yf) for d in data]
def _pivot():
    snames = _uniq(str(d.get(sf, "")) for d in data)
    xlabels = _uniq(str(d.get(xf, "")) for d in data)
    lookup = {(str(d.get(xf, "")), str(d.get(sf, ""))): d.get(yf, 0) for d in data}
    return xlabels, snames, [[_num(lookup.get((xl, s), 0), yf) for xl in xlabels] for s in snames]
def _groups():
    if any("values" in d and isinstance(d["values"], list) for d in data):
        return [str(d.get(xf, str(i))) for i, d in enumerate(data)], [[_num(v, "values") for v in d["values"]] for d in data]
    gm = {}
    for d in data: gm.setdefault(str(d.get(xf, "默认")), []).append(_num(d.get(yf), yf))
    return list(gm.keys()), list(gm.values())
def _squarify(values, x, y, w, h):
    items = sorted([(i, max(float(v), 0.0)) for i, v in enumerate(values) if float(v) > 0], key=lambda t: t[1], reverse=True)
    if sum(v for _, v in items) <= 0: raise ValueError("treemap 数据总和必须大于 0")
    out = []
    def _split(sub, rx, ry, rw, rh):
        if len(sub) == 1: out.append((sub[0][0], rx, ry, rw, rh)); return
        tot, acc, si = sum(v for _, v in sub), 0.0, 1
        for i, (_, v) in enumerate(sub[:-1], 1):
            acc += v; si = i
            if acc >= tot * 0.5: break
        ratio = sum(v for _, v in sub[:si]) / tot
        if rw >= rh: _split(sub[:si], rx, ry, rw*ratio, rh); _split(sub[si:], rx+rw*ratio, ry, rw*(1-ratio), rh)
        else: _split(sub[:si], rx, ry, rw, rh*ratio); _split(sub[si:], rx, ry+rh*ratio, rw, rh*(1-ratio))
    _split(items, x, y, w, h)
    return out

fig = plt.figure(figsize=(12, 8))
ax = None

try:
    if ctype in ("bar", "horizontal_bar"):
        ax = fig.add_subplot(111); labels, vals = _lv()
        if ctype == "bar":
            bars = ax.bar(labels, vals, color='#2563EB', edgecolor='white')
            ax.bar_label(bars, fmt='%.1f', fontsize=9); ax.tick_params(axis='x', rotation=30)
        else:
            bars = ax.barh(labels, vals, color='#2563EB', edgecolor='white')
            ax.bar_label(bars, fmt='%.1f', padding=4, fontsize=9)
    elif ctype in ("grouped_bar", "stacked_bar"):
        ax = fig.add_subplot(111)
        if sf:
            xlabels, snames, mat = _pivot()
            xpos, colors = np.arange(len(xlabels)), plt.cm.Set2(np.linspace(0, 1, max(len(snames), 2)))
            if ctype == "grouped_bar":
                w = 0.8 / max(len(snames), 1)
                for idx, (s, vals) in enumerate(zip(snames, mat)): ax.bar(xpos + idx*w, vals, w, label=s, color=colors[idx])
                ax.set_xticks(xpos + w*(len(snames)-1)/2)
            else:
                bottom = np.zeros(len(xlabels))
                for idx, (s, vals) in enumerate(zip(snames, mat)):
                    ax.bar(xpos, vals, bottom=bottom, label=s, color=colors[idx]); bottom += np.array(vals)
                ax.set_xticks(xpos)
            ax.set_xticklabels(xlabels, rotation=25, ha='right'); ax.legend()
        else:
            labels, vals = _lv(); ax.bar(labels, vals, color='#2563EB', edgecolor='white')
    elif ctype in ("line", "multi_line"):
        ax = fig.add_subplot(111)
        if sf:
            for s in _uniq(str(d.get(sf, "")) for d in data):
                sd = [d for d in data if str(d.get(sf, "")) == s]
                ax.plot([str(d.get(xf, str(i))) for i, d in enumerate(sd)], [_num(d.get(yf), yf) for d in sd], marker='o', linewidth=2, label=s)
            ax.legend()
        else:
            labels, vals = _lv(); ax.plot(labels, vals, marker='o', color='#2563EB', linewidth=2)
        ax.tick_params(axis='x', rotation=25)
    elif ctype == "area":
        ax = fig.add_subplot(111); labels, vals = _lv(); xs = range(len(labels))
        ax.fill_between(xs, vals, alpha=0.3, color='#2563EB'); ax.plot(xs, vals, color='#2563EB', linewidth=2)
        ax.set_xticks(xs); ax.set_xticklabels(labels, rotation=25, ha='right')
    elif ctype == "stacked_area":
        ax = fig.add_subplot(111)
        if sf:
            xlabels, snames, mat = _pivot()
            ax.stackplot(range(len(xlabels)), mat, labels=snames, alpha=0.75)
            ax.set_xticks(range(len(xlabels))); ax.set_xticklabels(xlabels, rotation=25, ha='right'); ax.legend(loc='upper left')
        else:
            labels, vals = _lv(); ax.stackplot(range(len(labels)), [vals], alpha=0.6, color=['#2563EB'])
            ax.set_xticks(range(len(labels))); ax.set_xticklabels(labels, rotation=25, ha='right')
    elif ctype in ("pie", "donut"):
        ax = fig.add_subplot(111); labels, vals = _lv()
        ax.pie(vals, labels=labels, autopct='%1.1f%%', startangle=90, pctdistance=0.82 if ctype == "donut" else 0.6,
               colors=plt.cm.Set3(np.linspace(0, 1, max(len(labels), 3))))
        if ctype == "donut": ax.add_artist(plt.Circle((0, 0), 0.62, fc='white'))
        ax.axis('equal')
    elif ctype in ("scatter", "bubble"):
        ax = fig.add_subplot(111)
        x = [_num(d.get("x", d.get(xf)), "x") for d in data]; y = [_num(d.get("y", d.get(yf)), "y") for d in data]
        s = [max(_num(d.get("size", d.get("z", 120)), "size"), 20.0) for d in data] if ctype == "bubble" else 75
        ax.scatter(x, y, s=s, color='#2563EB', alpha=0.55 if ctype == "bubble" else 0.75, edgecolors='#1E40AF' if ctype == "bubble" else 'white')
        ax.grid(True, linestyle='--', alpha=0.35)
    elif ctype == "histogram":
        ax = fig.add_subplot(111); vals = [_num(d.get(yf, d.get("value")), yf) for d in data]
        ax.hist(vals, bins=min(15, max(5, len(vals)//2)), color='#2563EB', alpha=0.78, edgecolor='white')
    elif ctype in ("box_plot", "violin"):
        ax = fig.add_subplot(111); labels, groups = _groups()
        if ctype == "box_plot":
            ax.boxplot(groups, tick_labels=labels, patch_artist=True, boxprops=dict(facecolor='#93C5FD', color='#1D4ED8'), medianprops=dict(color='#DC2626', linewidth=2))
            ax.tick_params(axis='x', rotation=25)
        else:
            for g in groups:
                if len(g) < 2: raise ValueError("violin 图表每组至少需要 2 个数值样本")
            parts = ax.violinplot(groups, showmeans=True, showmedians=True)
            for pc in parts['bodies']: pc.set_facecolor('#60A5FA'); pc.set_alpha(0.65)
            ax.set_xticks(range(1, len(labels)+1)); ax.set_xticklabels(labels, rotation=25, ha='right')
    elif ctype == "heatmap":
        ax = fig.add_subplot(111)
        if sf and all(sf in d for d in data):
            xlabels, ylabels, mat_list = _pivot(); mat = np.array(mat_list)
            im = ax.imshow(mat, cmap='YlOrRd', aspect='auto')
            ax.set_xticks(range(len(xlabels))); ax.set_xticklabels(xlabels, rotation=25, ha='right')
            ax.set_yticks(range(len(ylabels))); ax.set_yticklabels(ylabels)
            for yi in range(len(ylabels)):
                for xi in range(len(xlabels)): ax.text(xi, yi, f"{mat[yi, xi]:.1f}", ha='center', va='center', color='#111827', fontsize=9)
        else:
            vals = [_num(d.get(yf), yf) for d in data]; n = int(len(vals)**0.5) or 1
            im = ax.imshow(np.array(vals[:n*n]).reshape(n, n), cmap='YlOrRd', aspect='auto')
        plt.colorbar(im, ax=ax)
    elif ctype == "treemap":
        ax = fig.add_subplot(111); labels, vals = _lv(); tot = sum(vals)
        colors = plt.cm.Set3(np.linspace(0, 1, max(len(data), 3)))
        for idx, rx, ry, rw, rh in _squarify(vals, 0.0, 0.0, 100.0, 100.0):
            ax.add_patch(patches.Rectangle((rx, ry), rw, rh, facecolor=colors[idx], edgecolor='white', linewidth=2))
            ax.text(rx+rw/2, ry+rh/2, f"{labels[idx]}\n{vals[idx]:,.0f} ({vals[idx]/tot*100:.1f}%)", ha='center', va='center', fontsize=10, fontweight='bold', color='#1F2937')
        ax.set_xlim(0, 100); ax.set_ylim(0, 100); ax.axis('off')
    elif ctype == "radar":
        ax = fig.add_subplot(111, polar=True)
        if sf and any(sf in d for d in data):
            dims, snames, mat = _pivot(); ang = np.linspace(0, 2*np.pi, len(dims), endpoint=False).tolist(); ac = ang + ang[:1]
            for s, vals in zip(snames, mat): vc = vals + vals[:1]; ax.plot(ac, vc, 'o-', linewidth=2, label=s); ax.fill(ac, vc, alpha=0.18)
            ax.set_xticks(ang); ax.set_xticklabels(dims); ax.legend(loc='upper right', bbox_to_anchor=(1.2, 1.1))
        else:
            labels, vals = _lv(); ang = np.linspace(0, 2*np.pi, len(labels), endpoint=False).tolist()
            ax.plot(ang+ang[:1], vals+vals[:1], 'o-', color='#2563EB', linewidth=2); ax.fill(ang+ang[:1], vals+vals[:1], alpha=0.25, color='#2563EB')
            ax.set_xticks(ang); ax.set_xticklabels(labels)
    elif ctype == "polar":
        ax = fig.add_subplot(111, polar=True); labels, vals = _lv(); n = len(labels)
        ang = np.linspace(0, 2*np.pi, n, endpoint=False)
        ax.bar(ang, vals, width=2*np.pi/max(n,1)*0.85, color=plt.cm.viridis(np.linspace(0.2, 0.9, max(n,2))), alpha=0.85, edgecolor='white')
        ax.set_xticks(ang); ax.set_xticklabels(labels)
    elif ctype == "waterfall":
        ax = fig.add_subplot(111); labels, vals = _lv(); cum, cols, bots = 0.0, [], []
        for v in vals: bots.append(cum if v >= 0 else cum+v); cols.append('#22C55E' if v >= 0 else '#EF4444'); cum += v
        bars = ax.bar(labels, [abs(v) for v in vals], bottom=bots, color=cols, edgecolor='white')
        ax.bar_label(bars, labels=[f"{v:+.0f}" for v in vals], fontsize=9); ax.tick_params(axis='x', rotation=25)
    elif ctype == "funnel":
        ax = fig.add_subplot(111); labels, vals = _lv(); mv = max(vals) if vals else 1.0
        colors = plt.cm.Blues(np.linspace(0.45, 0.9, max(len(labels), 2)))
        for idx, (lbl, val, yp) in enumerate(zip(labels, vals, np.arange(len(labels))[::-1])):
            ax.barh(yp, val, left=(mv-val)/2.0, height=0.65, color=colors[idx], edgecolor='white')
            ax.text(mv/2.0, yp, f"{lbl}: {val:g} ({val/mv*100 if mv>0 else 0:.1f}%)", ha='center', va='center', color='white' if idx>=len(labels)//2 else '#111827', fontweight='bold')
        ax.set_yticks([]); ax.set_xlim(0, mv*1.05)
        for sp in ('top', 'right', 'left'): ax.spines[sp].set_visible(False)
    elif ctype == "gauge":
        ax = fig.add_subplot(111); item = data[0]; val = _num(item.get(yf, item.get("value")), yf); tgt = _num(item.get("target", 100), "target")
        ratio = max(0.0, min(1.0, val/tgt if tgt > 0 else 0.0))
        for a0, a1, c in ((120, 180, '#EF4444'), (60, 120, '#F59E0B'), (0, 60, '#22C55E')):
            ax.add_patch(patches.Wedge((0, 0), 1.0, a0, a1, width=0.25, facecolor=c, alpha=0.85))
        rad = np.deg2rad(180.0*(1.0-ratio))
        ax.plot([0, 0.78*np.cos(rad)], [0, 0.78*np.sin(rad)], color='#1E293B', linewidth=4)
        ax.add_patch(patches.Circle((0, 0), 0.06, facecolor='#1E293B'))
        ax.text(0, -0.22, f"{item.get(xf, '达成率')}: {val:g} / {tgt:g} ({ratio*100:.1f}%)", ha='center', va='center', fontsize=14, fontweight='bold')
        ax.set_xlim(-1.15, 1.15); ax.set_ylim(-0.4, 1.15); ax.set_aspect('equal'); ax.axis('off')
    elif ctype == "kpi_card":
        ax = fig.add_subplot(111); n = len(data); cols = min(3, n); rows_c = (n+cols-1)//cols
        ax.set_xlim(0, cols); ax.set_ylim(0, rows_c)
        for idx, item in enumerate(data):
            r, c = rows_c-1-(idx//cols), idx%cols
            ax.add_patch(patches.FancyBboxPatch((c+0.08, r+0.1), 0.84, 0.8, boxstyle="round,pad=0.03,rounding_size=0.06", facecolor='#F8FAFC', edgecolor='#CBD5E1', linewidth=1.5))
            val = _num(item.get(yf, item.get("value")), yf); unit, delta = str(item.get("unit", "")), str(item.get("delta", ""))
            ax.text(c+0.5, r+0.72, str(item.get(xf, f"指标 {idx+1}")), ha='center', va='center', fontsize=12, color='#475569', fontweight='bold')
            ax.text(c+0.5, r+0.45, f"{val:,.2f}{unit}" if val % 1 else f"{int(val):,}{unit}", ha='center', va='center', fontsize=18, color='#1E40AF', fontweight='bold')
            if delta: ax.text(c+0.5, r+0.22, f"环比 {delta}", ha='center', va='center', fontsize=10, color='#DC2626' if delta.startswith('-') else '#16A34A')
        ax.axis('off')
    elif ctype in ("candlestick", "ohlc"):
        ax = fig.add_subplot(111); labels = [str(d.get(xf, str(i))) for i, d in enumerate(data)]
        for idx, d in enumerate(data):
            op, hi, lo, cl = _num(d.get("open"),"open"), _num(d.get("high"),"high"), _num(d.get("low"),"low"), _num(d.get("close"),"close")
            col = '#EF4444' if cl >= op else '#22C55E'; ax.vlines(idx, lo, hi, color=col, linewidth=1.8)
            if ctype == "candlestick": ax.add_patch(patches.Rectangle((idx-0.25, min(op, cl)), 0.5, max(abs(cl-op), (hi-lo)*0.02 or 0.5), facecolor=col, edgecolor=col))
            else: ax.hlines(op, idx-0.25, idx, color=col, linewidth=2.2); ax.hlines(cl, idx, idx+0.25, color=col, linewidth=2.2)
        ax.set_xticks(range(len(labels))); ax.set_xticklabels(labels, rotation=20); ax.set_xlim(-0.6, len(labels)-0.4); ax.grid(True, linestyle='--', alpha=0.35)
    elif ctype == "sankey":
        ax = fig.add_subplot(111); flows = [(str(d["source"]), str(d["target"]), _num(d["value"], "value")) for d in data]
        srcs, tgts = {s for s,_,_ in flows}, {t for _,t,_ in flows}
        ln = _uniq([s for s,_,_ in flows if s not in tgts]) or _uniq([s for s,_,_ in flows])
        rn = _uniq([t for _,t,_ in flows if t not in srcs]) or _uniq([t for _,t,_ in flows])
        mn = _uniq([t for _,t,_ in flows if t in srcs and t not in ln and t not in rn])
        layers = [l for l in (ln, mn, rn) if l]; pos = {}
        for li, layer in enumerate(layers):
            xc = li / max(len(layers)-1, 1); ys = np.linspace(0.85, 0.15, len(layer)) if len(layer) > 1 else [0.5]
            for node, yc in zip(layer, ys):
                pos[node] = (xc, float(yc))
                ax.add_patch(patches.FancyBboxPatch((xc-0.06, yc-0.06), 0.12, 0.12, boxstyle="round,pad=0.01", facecolor='#1E40AF', edgecolor='white'))
                ax.text(xc, yc, node, ha='center', va='center', color='white', fontsize=9, fontweight='bold')
        mv = max(v for _,_,v in flows) or 1.0
        for s, t, v in flows:
            x0, y0 = pos[s]; x1, y1 = pos[t]
            verts = [(x0+0.06, y0), ((x0+x1)/2, y0), ((x0+x1)/2, y1), (x1-0.06, y1)]
            ax.add_patch(patches.PathPatch(MplPath(verts, [MplPath.MOVETO, MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4]), facecolor='none', edgecolor='#60A5FA', lw=2.0+12.0*(v/mv), alpha=0.55))
        ax.set_xlim(-0.15, 1.15); ax.set_ylim(0.0, 1.0); ax.axis('off')
    else:
        raise ValueError(f"不支持的图表类型: {ctype}")

    if ax is not None: ax.set_title(title, fontsize=14, fontweight='bold', pad=15)
    else: fig.suptitle(title, fontsize=14, fontweight='bold')

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always"); plt.tight_layout()
        plt.savefig(output_path, dpi=150, bbox_inches='tight', facecolor='white'); plt.close(fig)
        for w in caught:
            if "Glyph" in str(w.message): print(f"FONT_WARNING: {w.message}", file=sys.stderr)
    print(f"OK:{output_path}")
except Exception as e:
    plt.close('all'); print(f"CHART_ERROR: {e}", file=sys.stderr); sys.exit(1)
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
    """在断网沙箱中生成数据可视化图表（支持 26 种类型，输出 PNG 到 /workspace/charts/）。"""
    if chart_type not in CHART_TYPES:
        return f"不支持的图表类型: {chart_type}。支持: {', '.join(CHART_TYPES[:10])}... 共{len(CHART_TYPES)}种"

    try:
        data_list = json.loads(data) if isinstance(data, str) else data
        if not isinstance(data_list, list) or not data_list:
            return "错误: data 必须是非空 JSON 列表"
    except json.JSONDecodeError as exc:
        return f"数据格式错误: {exc}。data 必须是有效的 JSON 列表。"

    sandbox = get_sandbox()
    if sandbox is None:
        return "错误: 沙箱不可用。请确保 Docker 沙箱容器已启动。"

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_title = "".join(c if c.isalnum() or c in "-_" else "_" for c in title[:20])
    charts_dir = "/workspace/charts"
    output_path = f"{charts_dir}/chart_{chart_type}_{safe_title}_{ts}.png"
    params_path = f"{charts_dir}/_params_{ts}.json"
    script_path = f"{charts_dir}/_chart_script_{ts}.py"
    params = {
        "chart_type": chart_type, "data": data_list, "title": title,
        "output_path": output_path, "x_field": x_field, "y_field": y_field, "series_field": series_field,
    }

    try:
        sandbox.execute(f"mkdir -p {charts_dir}")
        sandbox.write_file(params_path, json.dumps(params, ensure_ascii=False))
        sandbox.write_file(script_path, CHART_SCRIPT)

        if not getattr(sandbox, "_chart_pkg_checked", False):
            if sandbox.execute("python3 -c 'import matplotlib, numpy'", timeout=10).exit_code != 0:
                return "错误: 沙箱镜像缺少 matplotlib/numpy，请使用 Dockerfile.sandbox 构建预打包镜像。"
            setattr(sandbox, "_chart_pkg_checked", True)

        result = sandbox.execute(f"python {script_path} {params_path}", timeout=30)
        sandbox.execute(f"rm -f {params_path} {script_path} 2>/dev/null || true")

        if result.exit_code == 0 and "OK:" in result.output and "FONT_WARNING:" not in result.output:
            if sandbox.file_exists(output_path):
                file_size = len(sandbox.read_file_bytes(output_path))
                agent_logger.info(f"Chart generated in sandbox: {output_path} ({file_size} bytes)")
                return (
                    f"✅ 图表已生成!\n标题: {title}\n类型: {chart_type}\n数据点: {len(data_list)}\n"
                    f"文件大小: {file_size / 1024:.1f} KB\n沙箱路径: {output_path}\n\n"
                    f"💡 如需下载到本地，请使用 download_sandbox_file 工具，传入沙箱路径: {output_path}"
                )
            return f"图表生成后文件未找到: {output_path}"
        return f"图表生成失败: {result.output[:500] if result.output else '未知错误'}"
    except Exception as exc:
        agent_logger.error(f"Chart generation error: {exc}")
        return f"图表生成异常: {exc}"
