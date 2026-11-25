"""四大 Agent 核心模块独立量化评测脚本（全动态实测，零硬编码指标）。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def evaluate_modules() -> dict:
    from langchain_core.messages import AIMessage
    from src.agent.harness import load_harness_config, should_use_grader
    from src.agent.main_agent import _upload_skills_to_sandbox, create_main_agent
    from src.agent.middlewares.review_gate import ReviewExecutionGate
    from src.agent.middlewares.stock_idempotency import WriteIdempotencyMiddleware
    from src.api_view.postgres_store import PostgresKVStore
    from src.api_view.web_config import get_pg_pool
    from src.mcp_server.http_base import compact_json
    from src.test.test_sandbox_minimal_skills import RecordingSandbox

    # Module 1: Routing & greeting skip on review_routing/dataset_v1.jsonl
    rr_path = ROOT / "evals/review_routing/dataset_v1.jsonl"
    cfg = load_harness_config()
    rr_total = 0
    rr_correct = 0
    if rr_path.exists():
        for line in rr_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            state = row.get("state")
            label = str(row.get("label") or "").strip().lower()
            if not isinstance(state, dict) or label not in {"skip", "review"}:
                continue
            rr_total += 1
            expected_use = label == "review"
            if should_use_grader(state, cfg) == expected_use:
                rr_correct += 1

    # Module 2: Atomic MCP tools & compact JSON reduction
    sample = {"code": 200, "data": {"records": [{"id": i, "partCode": f"PT-{i:03d}"} for i in range(10)]}}
    indented = json.dumps(sample, ensure_ascii=False, indent=2)
    compacted = compact_json(sample)
    token_reduction = round((len(indented) - len(compacted)) / len(indented), 4)

    class _Req:
        def __init__(self, tc):
            self.tool_call = tc

        def override(self, **kw):
            return _Req(kw["tool_call"])

    seen_ids = []

    async def _h(r):
        seen_ids.append(r.tool_call["args"].get("request_id"))
        return "ok"

    mw = WriteIdempotencyMiddleware()
    for tname in ("order_create", "inventory_inbound", "inventory_outbound"):
        await mw.awrap_tool_call(_Req({"name": tname, "id": f"id-{tname}", "args": {}}), _h)

    # Module 3: Isolated sandbox zero backend source leak & real Fail-Closed test
    sbx = RecordingSandbox()
    _upload_skills_to_sandbox(sbx)
    src_leaked = any("/workspace/src" in c for c in sbx.commands)

    fail_closed_ok = False
    orig_allow = os.environ.get("ALLOW_UNSAFE_LOCAL_SHELL")
    os.environ["ALLOW_UNSAFE_LOCAL_SHELL"] = "false"
    try:
        with patch("src.agent.backends.sandbox_manager.sandbox_manager.get_sandbox", side_effect=RuntimeError("docker down")):
            try:
                create_main_agent()
            except RuntimeError:
                fail_closed_ok = True
    finally:
        if orig_allow is None:
            os.environ.pop("ALLOW_UNSAFE_LOCAL_SHELL", None)
        else:
            os.environ["ALLOW_UNSAFE_LOCAL_SHELL"] = orig_allow

    # Module 4: Real PostgreSQL KV tenant isolation & ReviewExecutionGate anti-replay
    kv_isolated = False
    try:
        kv = PostgresKVStore(pool=get_pg_pool(), ensure_schema=True)
        kv.put(("user-preferences", "mod-u1"), "k", {"v": 1})
        u1 = kv.get(("user-preferences", "mod-u1"), "k")
        u2 = kv.get(("user-preferences", "mod-u2"), "k")
        kv.delete(("user-preferences", "mod-u1"), "k")
        kv_isolated = bool(u1 and u1.value.get("v") == 1 and u2 is None)
    except Exception:
        kv_isolated = False

    gate = ReviewExecutionGate(cfg)
    ai_write = AIMessage(content="", tool_calls=[{"name": "order_create", "args": {}, "id": "c1"}])
    gate_result = gate.after_agent({"messages": [ai_write]}, None)
    anti_replay_ok = isinstance(gate_result, dict) and gate_result.get("_review_write_attempted") is True

    return {
        "module_1_routing": {
            "dataset_samples": rr_total,
            "rule_accuracy": round(rr_correct / max(1, rr_total), 4),
        },
        "module_2_mcp_contract": {
            "write_idempotency_passthrough_rate": round(sum(1 for x in seen_ids if x) / 3, 4),
            "compact_json_char_reduction": token_reduction,
        },
        "module_3_sandbox": {
            "backend_source_leak_rate": 1.0 if src_leaked else 0.0,
            "fail_closed_rate": 1.0 if fail_closed_ok else 0.0,
        },
        "module_4_memory_and_harness": {
            "kv_tenant_isolation": 1.0 if kv_isolated else 0.0,
            "review_gate_anti_replay": 1.0 if anti_replay_ok else 0.0,
        },
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(evaluate_modules()), ensure_ascii=False, indent=2))
