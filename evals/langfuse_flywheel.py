"""AgentOps Bad Case 真实数据飞轮：PG/Langfuse 脱敏挖掘、四维归因与真实 Prompt 策略对比。"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any, Sequence

from langchain_core.messages import HumanMessage

from src.agent.observability import redact_payload
from src.agent.telemetry import estimate_tokens

FAILURE_CATEGORIES = (
    "tool_interface_failure",
    "reasoning_failure",
    "context_failure",
    "model_capability",
)


def classify_failure_category(record: dict[str, Any]) -> dict[str, str]:
    """基于真实运行证据将 Bad Case 归因到工业界标准四分类。"""
    tool_err = int(record.get("tool_error_count") or 0)
    status = str(record.get("status") or "").lower()
    comment = str(record.get("feedback_comment") or record.get("reason") or "")

    if tool_err > 0 or "工具报错" in comment or "timeout" in comment.lower() or "schema" in comment.lower():
        return {
            "failure_category": "tool_interface_failure",
            "attribution_reason": f"tool_error_count={tool_err} 或接口/参数契约异常",
        }
    if bool(record.get("loop_guard_tripped")) or "选错工具" in comment or "漏委派" in comment:
        return {
            "failure_category": "reasoning_failure",
            "attribution_reason": "循环护栏熔断或规划路由/工具选择偏差",
        }
    if bool(record.get("implicit_rephrase")) or bool(record.get("implicit_negative_cue")) or "指代" in comment or "记忆" in comment:
        return {
            "failure_category": "context_failure",
            "attribution_reason": "触发同义追问重述/负向纠错或上下文记忆缺失",
        }
    return {
        "failure_category": "model_capability",
        "attribution_reason": f"status={status or 'degraded'} / 显式点踩或生成质量未达量规",
    }


def _is_bad_record(item: dict[str, Any], max_score: float, min_latency_ms: float) -> bool:
    score = item.get("score")
    status = str(item.get("status") or "").lower()
    latency = float(item.get("latency_ms") or 0.0)
    return bool(
        status in {"failed", "error"}
        or (score is not None and float(score) <= max_score)
        or latency >= min_latency_ms
        or item.get("explicit_rating") == "down"
        or item.get("implicit_rephrase")
        or item.get("implicit_negative_cue")
        or int(item.get("tool_error_count") or 0) > 0
        or item.get("loop_guard_tripped")
    )


def mine_bad_cases_from_rows(
    rows: Sequence[dict[str, Any]],
    *,
    output_path: Path,
    max_score: float = 0.7,
    min_latency_ms: float = 10000.0,
) -> list[dict[str, Any]]:
    """从遥测或 Trace 原始记录筛选 Bad Case，二次脱敏并附加四维归因后写入 JSONL。"""
    bad_cases: list[dict[str, Any]] = []
    for raw_item in rows:
        item = dict(raw_item)
        if not _is_bad_record(item, max_score=max_score, min_latency_ms=min_latency_ms):
            continue
        if "trace_id" not in item and "turn_id" in item:
            item["trace_id"] = item["turn_id"]
        if "input" not in item and "user_query" in item:
            item["input"] = {"query": item["user_query"]}
        attr = classify_failure_category(item)
        item.update(attr)
        bad_cases.append(redact_payload(item))

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for row in bad_cases:
            fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str) + "\n")
    return bad_cases


def export_bad_cases(
    *,
    input_path: Path | None = None,
    output_path: Path,
    max_score: float = 0.7,
    min_latency_ms: float = 10000.0,
) -> list[dict[str, Any]]:
    """筛选低分/失败/高耗时/点踩/重述 Trace，二次脱敏并归因后导出为 JSONL。"""
    if input_path is None:
        raise ValueError("input_path is required when querying file traces; use mine_bad_cases_from_pg for DB")

    raw = json.loads(Path(input_path).read_text(encoding="utf-8"))
    traces = raw if isinstance(raw, list) else raw.get("traces", [])
    return mine_bad_cases_from_rows(
        traces,
        output_path=output_path,
        max_score=max_score,
        min_latency_ms=min_latency_ms,
    )


def mine_bad_cases_from_pg(
    *,
    output_path: Path,
    dsn: str | None = None,
    limit: int = 200,
    min_latency_ms: float = 10000.0,
) -> list[dict[str, Any]]:
    """直连 PostgreSQL agent_turn_telemetry 挖掘真实线上显式+隐式 Bad Case。"""
    import psycopg
    from src.agent.telemetry import fetch_telemetry_rows
    from src.api_view.web_config import ensure_agent_tables, get_pg_pool, get_postgres_dsn

    if dsn:
        with psycopg.connect(dsn) as conn:
            rows = conn.execute(
                """
                SELECT turn_id, thread_id, user_id, role, ab_variant, is_shadow,
                       user_query, assistant_preview, ttft_ms, latency_ms, token_estimate,
                       tool_calls, tool_error_count, loop_guard_tripped, status,
                       hitl_interrupted, hitl_resolved, implicit_rephrase, implicit_negative_cue,
                       explicit_rating, feedback_comment, created_at
                FROM agent_turn_telemetry
                WHERE is_shadow = FALSE
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (max(1, min(2000, int(limit))),),
            ).fetchall()
        keys = [
            "turn_id", "thread_id", "user_id", "role", "ab_variant", "is_shadow",
            "user_query", "assistant_preview", "ttft_ms", "latency_ms", "token_estimate",
            "tool_calls", "tool_error_count", "loop_guard_tripped", "status",
            "hitl_interrupted", "hitl_resolved", "implicit_rephrase", "implicit_negative_cue",
            "explicit_rating", "feedback_comment", "created_at",
        ]
        records = [dict(zip(keys, r)) for r in rows]
    else:
        pool = get_pg_pool()
        ensure_agent_tables(pool)
        records = [r for r in fetch_telemetry_rows(pool, limit=limit) if not r.get("is_shadow")]

    return mine_bad_cases_from_rows(
        records,
        output_path=output_path,
        min_latency_ms=min_latency_ms,
    )


def _load_prompt_policy(prompt_spec: str, base_cfg: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """加载真实 Prompt 文本或 YAML/JSON 策略文件（兼容 Python 3.12 超长内联提示词文本防 ENAMETOOLONG）。"""
    cfg = dict(base_cfg)
    is_file = False
    p = Path(prompt_spec) if "\n" not in prompt_spec and len(prompt_spec.encode("utf-8")) <= 240 else None
    if p is not None:
        try:
            is_file = p.exists() and p.is_file()
        except OSError:
            is_file = False

    if is_file and p is not None:
        text = p.read_text(encoding="utf-8")
        if p.suffix.lower() in {".yaml", ".yml", ".json"}:
            import yaml

            loaded = yaml.safe_load(text) or {}
            if isinstance(loaded, dict):
                cfg.update(loaded)
                prompt_text = str(loaded.get("system_prompt") or text)
                return cfg, prompt_text
        return cfg, text

    # 若传入策略标签（如默认主提示词 vs 精简提示词），读取真实 MAIN_SYSTEM_PROMPT 文本参与计量
    from src.agent.memory.prompts import MAIN_SYSTEM_PROMPT

    if prompt_spec:
        return cfg, f"[policy:{prompt_spec}]\n{MAIN_SYSTEM_PROMPT}"
    return cfg, MAIN_SYSTEM_PROMPT


def _score_prompt_against_samples(
    samples: list[dict[str, Any]],
    prompt_label: str,
    base_cfg: dict[str, Any],
) -> dict[str, Any]:
    """基于真实渲染 Prompt Token 估算与 ReviewPolicy 确定性路由对样本进行真实对比评估。"""
    from src.agent.harness import should_use_grader
    from src.agent.review_policy import ReviewPolicy

    cfg, prompt_text = _load_prompt_policy(prompt_label, base_cfg)
    policy = ReviewPolicy(cfg)
    prompt_tokens = estimate_tokens(prompt_text)

    passed = 0
    total_tokens = 0
    eval_latencies: list[float] = []
    recorded_latencies: list[float] = []

    for s in samples:
        query = str(((s.get("input") or {}).get("query")) or s.get("query") or s.get("user_query") or "")
        expected_tool = s.get("expected_tool")

        t0 = time.perf_counter()
        route = policy.rule({"messages": [HumanMessage(content=query)]})
        skipped_grader = (
            (route.decision == "skip")
            if route is not None
            else (not should_use_grader([HumanMessage(content=query)], cfg))
        )
        eval_ms = (time.perf_counter() - t0) * 1000.0
        eval_latencies.append(eval_ms)

        ok = (expected_tool is None and skipped_grader) or (expected_tool is not None and not skipped_grader)
        if ok:
            passed += 1

        total_tokens += prompt_tokens + estimate_tokens(query)
        if s.get("latency_ms") is not None:
            recorded_latencies.append(float(s["latency_ms"]))

    n = max(1, len(samples))
    avg_eval_ms = round(sum(eval_latencies) / n, 4)
    avg_rec_ms = round(sum(recorded_latencies) / len(recorded_latencies), 2) if recorded_latencies else avg_eval_ms
    return {
        "prompt": prompt_label,
        "pass_rate": round(passed / n, 4),
        "avg_tokens": round(total_tokens / n, 1),
        "avg_latency_ms": avg_rec_ms,
        "avg_eval_wall_ms": avg_eval_ms,
    }


def compare_prompts(
    *,
    dataset_path: Path,
    baseline_prompt: str,
    candidate_prompt: str,
) -> dict[str, Any]:
    """加载 JSONL 样本，输出新旧两版 Prompt 配置的真实并排量化对比报告。"""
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
    parser = argparse.ArgumentParser(description="Langfuse / PG Bad Case 飞轮工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_exp = sub.add_parser("export-bad-cases", help="导出脱敏 Bad Case 到 JSONL")
    p_exp.add_argument("--input", type=Path, required=True)
    p_exp.add_argument("--output", type=Path, required=True)
    p_exp.add_argument("--max-score", type=float, default=0.7)
    p_exp.add_argument("--min-latency-ms", type=float, default=10000.0)

    p_mine = sub.add_parser("mine-pg", help="从 PostgreSQL 遥测表挖掘线上 Bad Case")
    p_mine.add_argument("--output", type=Path, required=True)
    p_mine.add_argument("--limit", type=int, default=200)
    p_mine.add_argument("--min-latency-ms", type=float, default=10000.0)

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
    elif args.cmd == "mine-pg":
        rows = mine_bad_cases_from_pg(
            output_path=args.output,
            limit=args.limit,
            min_latency_ms=args.min_latency_ms,
        )
        print(json.dumps({"mined": len(rows), "output": str(args.output)}, ensure_ascii=False))
    elif args.cmd == "compare-prompts":
        report = compare_prompts(
            dataset_path=args.dataset,
            baseline_prompt=args.baseline,
            candidate_prompt=args.candidate,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
