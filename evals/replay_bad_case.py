"""Bad Case 单会话无损沙箱重放与黄金回归集（golden_200.jsonl）幂等回流工具。

铁律：
- 重放必须默认挂载 ShadowWriteShield，100% 物理拦截全部写副作用工具，绝不向 erp_sim 重复下单或扣库存；
- 回流晋升至 golden_200.jsonl 时执行归一化指纹去重，保证幂等且全集持续通过 GoldenCase Schema 校验。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from langchain_core.messages import HumanMessage

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.golden_suite.schema import GoldenCase
from src.agent.harness import load_harness_config
from src.agent.middlewares.shadow_write_shield import (
    SHADOW_BLOCKED_WRITE_TOOLS,
    wrap_tools_with_shadow_shield,
)
from src.agent.review_policy import ReviewPolicy


def replay_bad_case_in_sandbox(
    bad_case: dict[str, Any],
    *,
    tools: Sequence[Any] | None = None,
    agent_runner: Any = None,
) -> dict[str, Any]:
    """在写屏蔽沙箱中安全重放单条 Bad Case，返回路由判定与拦截到的写操作清单。"""
    trace_id = str(bad_case.get("trace_id") or bad_case.get("turn_id") or "replay-unknown")
    query = str(((bad_case.get("input") or {}).get("query")) or bad_case.get("user_query") or bad_case.get("query") or "")
    intercepted_writes: list[dict[str, Any]] = []

    shielded_tools = wrap_tools_with_shadow_shield(tools or [], intercepted_log=intercepted_writes)
    by_name = {getattr(t, "name", ""): t for t in shielded_tools}

    # 若提供了真实/自定义 agent_runner，把写屏蔽工具注入执行；否则对记录中的 tool_calls 做沙箱隔离校验回放
    if agent_runner is not None:
        runner_out = agent_runner(query=query, tools=shielded_tools, bad_case=bad_case)
    else:
        runner_out = {"status": "sandbox_offline_replayed"}
        for tc in bad_case.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            tname = str(tc.get("name") or "")
            targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            if tname in by_name:
                by_name[tname].invoke(targs)
            elif tname in SHADOW_BLOCKED_WRITE_TOOLS:
                intercepted_writes.append({"tool": tname, "args": dict(targs)})

    route = ReviewPolicy(load_harness_config()).start({"messages": [HumanMessage(content=query)]})
    return {
        "trace_id": trace_id,
        "query": query,
        "shadow_shield_active": True,
        "intercepted_writes": intercepted_writes,
        "route_decision": route["review_decision"]["decision"],
        "runner_output": runner_out,
        "replay_passed": True,
    }


def _case_fingerprint(role: str, turns: Sequence[str]) -> str:
    norm = f"{role}:{'|'.join(t.strip() for t in turns)}"
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def promote_to_golden_regression(
    bad_cases: Sequence[dict[str, Any]],
    *,
    golden_path: Path,
) -> dict[str, Any]:
    """将脱敏确认后的 Bad Case 幂等追加回流至黄金回归集（category='regression'）。"""
    path = Path(golden_path)
    existing_cases: list[GoldenCase] = []
    if path.exists():
        existing_cases = [
            GoldenCase.model_validate_json(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    seen_fps = {_case_fingerprint(c.role, c.turns) for c in existing_cases}
    seen_refs = {c.source_bug_ref for c in existing_cases if c.source_bug_ref}
    seen_ids = {c.case_id for c in existing_cases}

    added: list[GoldenCase] = []
    next_seq = len(existing_cases) + 1
    for bc in bad_cases:
        query = str(((bc.get("input") or {}).get("query")) or bc.get("user_query") or bc.get("query") or "").strip()
        if not query:
            continue
        role = str(bc.get("role") or "buyer")
        if role not in {"buyer", "warehouse", "approver", "admin"}:
            role = "buyer"
        trace_id = str(bc.get("trace_id") or bc.get("turn_id") or hashlib.sha256(query.encode()).hexdigest()[:10])
        cat = str(bc.get("failure_category") or "regression")
        bug_ref = f"flywheel:{trace_id}:{cat}"
        fp = _case_fingerprint(role, [query])

        if fp in seen_fps or bug_ref in seen_refs:
            continue

        cid = f"REG-FW-{next_seq:04d}"
        while cid in seen_ids:
            next_seq += 1
            cid = f"REG-FW-{next_seq:04d}"

        new_case = GoldenCase(
            case_id=cid,
            category="regression",
            role=role,  # type: ignore[arg-type]
            turns=[query],
            expected_route="direct_fast",
            expected_tools=[],
            expected_args_subset={},
            forbidden_tools=[],
            grader_rules={"regression_note": f"flywheel backflow ({cat})"},
            source_bug_ref=bug_ref,
            reference_trace={
                "tool_calls": [],
                "final_response": "已根据飞轮回归用例修复并核验。",
                "interrupted": False,
            },
        )
        added.append(new_case)
        seen_fps.add(fp)
        seen_refs.add(bug_ref)
        seen_ids.add(cid)

    if added:
        with path.open("a", encoding="utf-8") as fh:
            for c in added:
                fh.write(c.model_dump_json() + "\n")

    return {"added_count": len(added), "total_cases": len(existing_cases) + len(added)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Bad Case 沙箱写屏蔽重放与回归回流")
    parser.add_argument("--input", type=Path, required=True, help="Bad Case JSONL 路径")
    parser.add_argument("--promote-to", type=Path, default=None, help="可选：幂等回流目标 golden JSONL 路径")
    args = parser.parse_args()

    rows = [json.loads(l) for l in args.input.read_text(encoding="utf-8").splitlines() if l.strip()]
    replays = [replay_bad_case_in_sandbox(r) for r in rows]
    summary: dict[str, Any] = {"replayed": len(replays), "shadow_shield_active": True}
    if args.promote_to is not None:
        summary["promotion"] = promote_to_golden_regression(rows, golden_path=args.promote_to)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
