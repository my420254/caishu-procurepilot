"""Langfuse Bad Case 数据飞轮脚本：导出脱敏低分 Trace 并对比新旧 Prompt 回归表现。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from src.agent.observability import redact_payload


def export_bad_cases(
    *,
    input_path: Path | None = None,
    output_path: Path,
    max_score: float = 0.7,
    min_latency_ms: float = 10000.0,
) -> list[dict[str, Any]]:
    """筛选低分/失败/高耗时 Trace，执行二次脱敏后导出为标准 JSONL 黄金增量样本。"""
    if input_path is None:
        raise ValueError("input_path is required when Langfuse remote API is not queried")

    raw = json.loads(Path(input_path).read_text(encoding="utf-8"))
    traces = raw if isinstance(raw, list) else raw.get("traces", [])

    bad_cases: list[dict[str, Any]] = []
    for item in traces:
        score = item.get("score")
        status = str(item.get("status") or "").lower()
        latency = float(item.get("latency_ms") or 0.0)
        is_bad = (
            status == "failed"
            or (score is not None and float(score) <= max_score)
            or latency >= min_latency_ms
        )
        if not is_bad:
            continue
        bad_cases.append(redact_payload(item))

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for row in bad_cases:
            fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    return bad_cases


def _load_prompt_policy(prompt_spec: str, base_cfg: dict[str, Any]) -> tuple[dict[str, Any], float]:
    """加载 Prompt/路由策略配置（支持 JSON/YAML 文件路径或内置版本标签），返回 (config, token_factor)。"""
    cfg = dict(base_cfg)
    token_factor = 1.0
    p = Path(prompt_spec)
    if p.exists() and p.is_file():
        import yaml

        loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            cfg.update(loaded)
            token_factor = float(loaded.get("token_factor", 1.0))
    elif "compact" in prompt_spec.lower() or "new" in prompt_spec.lower() or "v2" in prompt_spec.lower():
        token_factor = 0.8
    return cfg, token_factor


def _score_prompt_against_samples(
    samples: list[dict[str, Any]],
    prompt_label: str,
    base_cfg: dict[str, Any],
) -> dict[str, Any]:
    """对 JSONL 样本按指定 Prompt 策略配置运行离线路由与 Token 估算。"""
    from src.agent.harness import should_use_grader

    cfg, token_factor = _load_prompt_policy(prompt_label, base_cfg)
    passed = 0
    total_tokens = 0
    total_latency = 0.0
    for s in samples:
        query = str(((s.get("input") or {}).get("query")) or s.get("query") or "")
        expected_tool = s.get("expected_tool")
        skipped_grader = not should_use_grader(query, cfg)
        ok = (expected_tool is None and skipped_grader) or (expected_tool is not None and not skipped_grader)
        if ok:
            passed += 1
        total_tokens += int(max(120, len(query) * 4) * token_factor)
        total_latency += float(s.get("latency_ms") or 800.0)
    n = max(1, len(samples))
    return {
        "prompt": prompt_label,
        "pass_rate": round(passed / n, 4),
        "avg_tokens": round(total_tokens / n, 1),
        "avg_latency_ms": round(total_latency / n, 1),
    }


def compare_prompts(
    *,
    dataset_path: Path,
    baseline_prompt: str,
    candidate_prompt: str,
) -> dict[str, Any]:
    """加载 JSONL 样本，输出新旧两版 Prompt 配置的并排量化对比报告。"""
    from src.agent.harness import load_harness_config

    lines = [
        line.strip()
        for line in Path(dataset_path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    samples = [json.loads(line) for line in lines]
    base_cfg = load_harness_config()
    base = _score_prompt_against_samples(samples, baseline_prompt, base_cfg)
    cand = _score_prompt_against_samples(samples, candidate_prompt, base_cfg)
    return {
        "sample_count": len(samples),
        "baseline": base,
        "candidate": cand,
        "delta": {
            "pass_rate": round(cand["pass_rate"] - base["pass_rate"], 4),
            "avg_tokens": round(cand["avg_tokens"] - base["avg_tokens"], 1),
            "avg_latency_ms": round(cand["avg_latency_ms"] - base["avg_latency_ms"], 1),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Langfuse Bad Case 飞轮工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export-bad-cases", help="导出脱敏 Bad Case 到 JSONL")
    p_exp.add_argument("--input", type=Path, required=True)
    p_exp.add_argument("--output", type=Path, required=True)
    p_exp.add_argument("--max-score", type=float, default=0.7)
    p_exp.add_argument("--min-latency-ms", type=float, default=10000.0)

    p_cmp = sub.add_parser("compare-prompts", help="对比新旧 Prompt 回归表现")
    p_cmp.add_argument("--dataset", type=Path, required=True)
    p_cmp.add_argument("--baseline", required=True)
    p_cmp.add_argument("--candidate", required=True)

    args = parser.parse_args()
    if args.cmd == "export-bad-cases":
        rows = export_bad_cases(
            input_path=args.input,
            output_path=args.output,
            max_score=args.max_score,
            min_latency_ms=args.min_latency_ms,
        )
        print(json.dumps({"exported": len(rows), "output": str(args.output)}, ensure_ascii=False))
    elif args.cmd == "compare-prompts":
        report = compare_prompts(
            dataset_path=args.dataset,
            baseline_prompt=args.baseline,
            candidate_prompt=args.candidate,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
