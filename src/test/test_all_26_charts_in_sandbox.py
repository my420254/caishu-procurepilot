"""TDD suite for Issue 02: All 26 CHART_TYPES real Matplotlib rendering in offline Docker sandbox,
CJK font integrity (WenQuanYi Micro Hei), and honest error reporting (no fake OK:).
"""
from __future__ import annotations

import json
import struct
import subprocess
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from src.agent.backends.custom_opensandbox import CustomOpenSandbox
from src.agent.backends.sandbox_holder import bind_sandbox, reset_sandbox, set_sandbox
from src.agent.tools import chart_generator, download_sandbox_file


def _sample_payloads() -> dict[str, dict]:
    """26 distinct procurement-flavored datasets covering every CHART_TYPES variant."""
    return {
        "bar": {
            "data": [{"label": "绿的谐波", "value": 128000}, {"label": "汇川技术", "value": 96000}, {"label": "基恩士", "value": 152000}],
            "title": "各供应商采购总额柱状图",
        },
        "horizontal_bar": {
            "data": [{"label": "谐波减速机", "value": 45}, {"label": "伺服电机", "value": 32}, {"label": "六维力传感器", "value": 18}],
            "title": "库存缺口水平条形图",
        },
        "grouped_bar": {
            "data": [
                {"supplier": "绿的谐波", "part": "CSF-17-80", "price": 2680},
                {"supplier": "绿的谐波", "part": "LCS-25-100", "price": 3450},
                {"supplier": "汇川技术", "part": "CSF-17-80", "price": 2590},
                {"supplier": "汇川技术", "part": "LCS-25-100", "price": 3390},
            ],
            "title": "供应商物料报价分组柱状图",
            "x_field": "supplier",
            "y_field": "price",
            "series_field": "part",
        },
        "stacked_bar": {
            "data": [
                {"month": "2026-09", "category": "传动", "amount": 42000},
                {"month": "2026-09", "category": "伺服", "amount": 31000},
                {"month": "2026-10", "category": "传动", "amount": 53000},
                {"month": "2026-10", "category": "伺服", "amount": 38000},
            ],
            "title": "月度品类采购堆叠柱状图",
            "x_field": "month",
            "y_field": "amount",
            "series_field": "category",
        },
        "line": {
            "data": [{"label": "2026-07", "value": 85000}, {"label": "2026-08", "value": 92000}, {"label": "2026-09", "value": 110000}],
            "title": "月度采购金额趋势折线图",
        },
        "multi_line": {
            "data": [
                {"month": "2026-07", "supplier": "绿的谐波", "amount": 42000},
                {"month": "2026-08", "supplier": "绿的谐波", "amount": 48000},
                {"month": "2026-07", "supplier": "汇川技术", "amount": 36000},
                {"month": "2026-08", "supplier": "汇川技术", "amount": 51000},
            ],
            "title": "多供应商采购趋势对比",
            "x_field": "month",
            "y_field": "amount",
            "series_field": "supplier",
        },
        "area": {
            "data": [{"label": "Q1", "value": 180000}, {"label": "Q2", "value": 240000}, {"label": "Q3", "value": 295000}],
            "title": "季度累计采购面积图",
        },
        "stacked_area": {
            "data": [
                {"month": "2026-07", "category": "减速机", "amount": 40000},
                {"month": "2026-08", "category": "减速机", "amount": 46000},
                {"month": "2026-07", "category": "传感器", "amount": 25000},
                {"month": "2026-08", "category": "传感器", "amount": 32000},
            ],
            "title": "品类采购堆叠面积图",
            "x_field": "month",
            "y_field": "amount",
            "series_field": "category",
        },
        "pie": {
            "data": [{"label": "精密传动", "value": 45}, {"label": "伺服驱动", "value": 35}, {"label": "传感视觉", "value": 20}],
            "title": "采购品类占比饼图",
        },
        "donut": {
            "data": [{"label": "A级供应商", "value": 72}, {"label": "B级供应商", "value": 23}, {"label": "C级供应商", "value": 5}],
            "title": "供应商信用等级环形图",
        },
        "scatter": {
            "data": [{"x": 7, "y": 2680}, {"x": 14, "y": 2450}, {"x": 21, "y": 2200}, {"x": 10, "y": 2590}],
            "title": "交期天数与单价散点图",
        },
        "bubble": {
            "data": [{"x": 7, "y": 2680, "size": 300}, {"x": 14, "y": 2450, "size": 650}, {"x": 21, "y": 2200, "size": 900}],
            "title": "交期-单价-采购量气泡图",
        },
        "histogram": {
            "data": [{"value": v} for v in [860, 920, 1200, 1250, 1480, 2680, 2750, 3100, 3450, 4200, 8900]],
            "title": "零部件采购单价分布直方图",
        },
        "box_plot": {
            "data": [
                {"label": "绿的谐波", "values": [2400, 2550, 2680, 2790, 3100]},
                {"label": "汇川技术", "values": [820, 860, 950, 1100, 1280]},
                {"label": "上银科技", "values": [1350, 1500, 1620, 1780, 1950]},
            ],
            "title": "各供应商单价分布箱线图",
        },
        "violin": {
            "data": [
                {"label": "A区传动库", "values": [12, 18, 22, 25, 30, 34, 40]},
                {"label": "B区伺服库", "values": [8, 10, 15, 19, 21, 24, 28]},
            ],
            "title": "各库区周转天数小提琴图",
        },
        "heatmap": {
            "data": [
                {"x": "绿的谐波", "series": "Q1", "value": 92},
                {"x": "绿的谐波", "series": "Q2", "value": 96},
                {"x": "汇川技术", "series": "Q1", "value": 88},
                {"x": "汇川技术", "series": "Q2", "value": 94},
            ],
            "title": "供应商季度履约评分热力图",
            "x_field": "x",
            "y_field": "value",
            "series_field": "series",
        },
        "treemap": {
            "data": [
                {"label": "谐波减速机", "value": 420000},
                {"label": "伺服电机", "value": 310000},
                {"label": "六维力传感器", "value": 190000},
                {"label": "直线导轨", "value": 120000},
            ],
            "title": "采购金额品类矩形树图",
        },
        "radar": {
            "data": [
                {"label": "价格优势", "value": 85},
                {"label": "准时交货", "value": 94},
                {"label": "质量合格率", "value": 98},
                {"label": "售后响应", "value": 90},
                {"label": "账期弹性", "value": 78},
            ],
            "title": "核心供应商五维评估雷达图",
        },
        "polar": {
            "data": [
                {"label": "1月", "value": 42},
                {"label": "2月", "value": 35},
                {"label": "3月", "value": 58},
                {"label": "4月", "value": 64},
                {"label": "5月", "value": 71},
                {"label": "6月", "value": 83},
            ],
            "title": "月度下单频次极坐标玫瑰图",
        },
        "waterfall": {
            "data": [
                {"label": "期初预算", "value": 500000},
                {"label": "批量折扣", "value": -45000},
                {"label": "加急空运", "value": 18000},
                {"label": "关税调整", "value": -12000},
            ],
            "title": "采购成本变动瀑布图",
        },
        "funnel": {
            "data": [
                {"label": "询价发出", "value": 120},
                {"label": "收到报价", "value": 86},
                {"label": "技术初审", "value": 52},
                {"label": "正式下单", "value": 34},
            ],
            "title": "寻源采购转化漏斗图",
        },
        "gauge": {
            "data": [{"label": "季度降本达成率", "value": 86.5, "target": 100}],
            "title": "采购降本目标达成仪表盘",
        },
        "kpi_card": {
            "data": [
                {"label": "采购总额", "value": 1285400, "unit": "元", "delta": "+12.4%"},
                {"label": "按时交付率", "value": 96.8, "unit": "%", "delta": "+1.8%"},
                {"label": "低库存预警SKU", "value": 7, "unit": "项", "delta": "-2"},
            ],
            "title": "采枢采购核心 KPI 看板",
        },
        "candlestick": {
            "data": [
                {"label": "W1", "open": 2650, "high": 2720, "low": 2610, "close": 2700},
                {"label": "W2", "open": 2700, "high": 2750, "low": 2660, "close": 2680},
                {"label": "W3", "open": 2680, "high": 2740, "low": 2640, "close": 2730},
            ],
            "title": "原材料基准报价K线图",
        },
        "ohlc": {
            "data": [
                {"label": "W1", "open": 850, "high": 890, "low": 830, "close": 880},
                {"label": "W2", "open": 880, "high": 910, "low": 845, "close": 860},
                {"label": "W3", "open": 860, "high": 900, "low": 850, "close": 895},
            ],
            "title": "伺服电机采购价OHLC图",
        },
        "sankey": {
            "data": [
                {"source": "总采购预算", "target": "绿的谐波", "value": 450},
                {"source": "总采购预算", "target": "汇川技术", "value": 320},
                {"source": "绿的谐波", "target": "A区传动库", "value": 450},
                {"source": "汇川技术", "target": "B区伺服库", "value": 320},
            ],
            "title": "采购资金流向桑基图",
        },
    }


def _png_dimensions(png_bytes: bytes) -> tuple[int, int]:
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", png_bytes[16:24])
    return width, height


@pytest.fixture(scope="module")
def offline_sandbox_container():
    name = f"erp-sandbox-chart-test-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        [
            "docker", "run", "-d", "--rm",
            "--name", name,
            "--network", "none",
            "-w", "/workspace",
            "erp-sandbox:latest",
            "sleep", "600",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    sbx = CustomOpenSandbox(container_name=name, work_dir="/workspace", timeout=60)
    try:
        yield sbx
    finally:
        sbx.destroy_container()


def test_c_chart_26_all_rendered_in_offline_sandbox(offline_sandbox_container, tmp_path: Path):
    """C-CHART-26-ALL: All 26 CHART_TYPES must render real PNGs in offline Docker without CJK glyph warnings."""
    payloads = _sample_payloads()
    assert set(payloads.keys()) == set(chart_generator.CHART_TYPES)

    # Verify CHART_SCRIPT has no fake `else:` bar fallback
    assert "else:\n        labels =" not in chart_generator.CHART_SCRIPT

    uid = "test_chart_26"
    set_sandbox(offline_sandbox_container, uid)
    tok = bind_sandbox(uid)
    try:
        with patch.object(download_sandbox_file, "DOWNLOAD_DIR", tmp_path):
            for ctype in chart_generator.CHART_TYPES:
                spec = payloads[ctype]
                res = chart_generator.generate_chart.invoke({
                    "chart_type": ctype,
                    "data": json.dumps(spec["data"], ensure_ascii=False),
                    "title": spec["title"],
                    "x_field": spec.get("x_field", "label"),
                    "y_field": spec.get("y_field", "value"),
                    "series_field": spec.get("series_field", ""),
                })
                assert "✅ 图表已生成!" in res, f"{ctype} failed: {res}"
                assert "Glyph" not in res
                # Extract sandbox path
                path_line = [ln for ln in res.splitlines() if ln.startswith("沙箱路径:")]
                assert path_line, f"Missing sandbox path for {ctype}: {res}"
                sbx_path = path_line[0].split("沙箱路径:", 1)[1].strip()

                dl_res = download_sandbox_file.download_sandbox_file.invoke({"remote_path": sbx_path})
                assert "错误" not in dl_res and "/api/download/" in dl_res, f"Download failed for {ctype}: {dl_res}"
                local_file = tmp_path / Path(sbx_path).name
                assert local_file.exists()
                raw = local_file.read_bytes()
                w, h = _png_dimensions(raw)
                assert w >= 400 and h >= 250, f"Too small image for {ctype}: {w}x{h}"
                assert len(raw) >= 8_000, f"Suspiciously empty image for {ctype}: {len(raw)} bytes"
    finally:
        reset_sandbox(tok)
        set_sandbox(None, uid)


def test_c_chart_negative_error_not_swallowed(offline_sandbox_container):
    """Invalid numeric or missing OHLC fields must fail honestly, never return fake OK."""
    uid = "test_chart_neg"
    set_sandbox(offline_sandbox_container, uid)
    tok = bind_sandbox(uid)
    try:
        bad_bar = chart_generator.generate_chart.invoke({
            "chart_type": "bar",
            "data": json.dumps([{"label": "A", "value": "not_a_number"}]),
            "title": "错误数值测试",
        })
        assert "✅" not in bad_bar
        assert "错误" in bad_bar or "失败" in bad_bar

        bad_candle = chart_generator.generate_chart.invoke({
            "chart_type": "candlestick",
            "data": json.dumps([{"label": "W1", "value": 100}]),
            "title": "缺失OHLC测试",
        })
        assert "✅" not in bad_candle
        assert "错误" in bad_candle or "失败" in bad_candle
    finally:
        reset_sandbox(tok)
        set_sandbox(None, uid)
