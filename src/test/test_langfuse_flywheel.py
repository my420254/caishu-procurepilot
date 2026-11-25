"""Issue 06 飞轮测试：Bad Case 导出脱敏与新旧 Prompt 对比回归。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_langfuse_flywheel_export_and_compare_prompts(tmp_path: Path):
    from evals.langfuse_flywheel import compare_prompts, export_bad_cases

    raw_traces = [
        {
            "trace_id": "tr-1",
            "input": {"query": "查谐波减速机库存，联系 13900001111"},
            "expected_tool": "part_search",
            "score": 0.4,
            "status": "failed",
            "latency_ms": 4200,
            "api_key": "sk-bad-secret-1234567890",
        },
        {
            "trace_id": "tr-2",
            "input": {"query": "你好"},
            "expected_tool": None,
            "score": 1.0,
            "status": "completed",
            "latency_ms": 400,
        },
    ]
    input_file = tmp_path / "traces.json"
    input_file.write_text(json.dumps(raw_traces, ensure_ascii=False), encoding="utf-8")

    out_jsonl = tmp_path / "bad_cases.jsonl"
    exported = export_bad_cases(
        input_path=input_file,
        output_path=out_jsonl,
        max_score=0.7,
    )
    assert len(exported) == 1
    content = out_jsonl.read_text(encoding="utf-8")
    assert "sk-bad-secret-1234567890" not in content
    assert "13900001111" not in content
    assert "谐波减速机" in content

    report = compare_prompts(
        dataset_path=out_jsonl,
        baseline_prompt="v1-old",
        candidate_prompt="v2-new",
    )
    assert report["sample_count"] == 1
    assert "baseline" in report and "candidate" in report
    assert "delta" in report
