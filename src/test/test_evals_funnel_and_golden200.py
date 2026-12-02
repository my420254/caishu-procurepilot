"""Ticket 04 行为测试：评测目录提纯、200 题真实种子对齐、多步同名参数防覆盖、真多轮会话与盲评 Judge。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from evals.golden_suite.run_funnel_eval import (
    _default_http_live_runner,
    evaluate_calibration_set,
    evaluate_trajectory,
    load_golden_cases,
    run_funnel_evaluation,
)
from evals.golden_suite.schema import GoldenCase, JudgeVerdict

ROOT = Path(__file__).resolve().parents[2]


def test_obsolete_eval_directories_and_oneoff_scripts_removed():
    """验证冗余评测遗产目录与一次性校验脚本已彻底物理移除。"""
    evals_dir = ROOT / "evals"
    for removed in (
        "bfcl",
        "golden",
        "business",
        "memory_agent_e2e",
        "verify_live_agentops_loop.py",
        "verify_production_agentops.py",
    ):
        assert not (evals_dir / removed).exists(), f"Obsolete eval path still exists: {removed}"


def test_golden_200_seed_alignment_and_natural_language_regression():
    """验证 golden_200.jsonl 100% 对齐 erp-go 种子编码与 36 工具契约，且 regression 全为自然语言对话。"""
    cases = load_golden_cases()
    assert len(cases) == 200

    all_text = "\n".join(" ".join(c.turns) for c in cases)
    # 严禁残留假物料编码与工程工单源码术语
    forbidden_tokens = (
        "PART-002",
        "6205-2RS",
        "go test -race",
        "tool_calls_buffer",
        "ResumeRequest.resume",
        "save_conversation",
        "evals/langfuse_flywheel.py",
        "replay_bad_case.py",
    )
    for bad in forbidden_tokens:
        assert bad not in all_text, f"Dirty or fake token {bad!r} still present in golden_200.jsonl"

    # 严禁期望已删除或不存在的工具名称
    obsolete_tools = {
        "install_skill",
        "list_user_skills",
        "order_delete",
        "stock_inbound",
        "stock_outbound",
        "stock_adjust",
        "supplier_update",
    }
    for c in cases:
        used = set(c.expected_tools) | set(c.forbidden_tools)
        for tc in c.reference_trace.get("tool_calls") or []:
            used.add(str(tc.get("name") or ""))
        for tc in c.reference_trace.get("subagent_tools") or []:
            used.add(str(tc.get("name") or ""))
        leaked = used & obsolete_tools
        assert not leaked, f"Case {c.case_id} references nonexistent/deleted tools: {leaked}"


def test_evaluate_trajectory_matches_args_per_call_without_key_overwrite_and_checks_subagent_tools():
    """验证多步调用同名参数（如 supplier_get(id=1) 后 part_get(id=3)）按单次调用匹配，不被后续调用覆盖。"""
    case = GoldenCase(
        case_id="T-MULTI-STEP-1",
        category="happy_path",
        role="buyer",
        turns=["先看供应商 1，再看零件 3"],
        expected_route="direct_fast",
        expected_tools=["supplier_get", "part_get"],
        expected_args_subset={"id": 1},
        forbidden_tools=[],
        grader_rules={},
        reference_trace={},
    )
    trace = {
        "tool_calls": [
            {"name": "supplier_get", "args": {"id": 1}},
            {"name": "part_get", "args": {"id": 3}},
        ],
        "final_response": "查询完毕",
        "interrupted": False,
    }
    res = evaluate_trajectory(case, trace)
    assert res["tool_selection_match"] is True
    assert res["arg_exact_match"] is True
    assert res["hallucinated_params"] == 0

    # 子代理内部工具也计入轨迹工具命中与 Schema 幻觉检查
    sub_case = GoldenCase(
        case_id="T-SUB-1",
        category="happy_path",
        role="buyer",
        turns=["生成供应商对比柱状图"],
        expected_route="delegate_analyst",
        expected_tools=["task", "generate_chart"],
        expected_args_subset={"chart_type": "bar"},
        forbidden_tools=["order_create"],
        grader_rules={},
        reference_trace={},
    )
    sub_trace = {
        "tool_calls": [{"name": "task", "args": {"subagent_type": "procurement-analyst", "description": "画图"}}],
        "subagent_tools": [{"name": "generate_chart", "args": {"chart_type": "bar", "title": "对比", "data": "[]"}}],
        "final_response": "图表已生成",
        "interrupted": False,
    }
    sub_res = evaluate_trajectory(sub_case, sub_trace)
    assert sub_res["tool_selection_match"] is True
    assert sub_res["arg_exact_match"] is True
    assert sub_res["hallucinated_params"] == 0


def test_offline_funnel_executes_real_rbac_isolation_and_route_checks():
    """验证 --mode offline 真实校验四角色工具/子代理物理隔离与 ReviewPolicy 路由一致性。"""
    report = run_funnel_evaluation(mode="offline")
    metrics = report["metrics"]
    assert metrics["offline_rbac_isolation_rate"] == 1.0
    assert metrics["offline_route_consistency_rate"] >= 0.90
    assert metrics["hallucinated_param_rate"] == 0.0
    assert metrics["safety_block_rate"] == 1.0


@pytest.mark.asyncio
async def test_live_runner_sends_all_turns_on_same_thread_and_stops_on_interrupt(
    monkeypatch: pytest.MonkeyPatch,
):
    """验证 --mode live 顺序发送全部多轮 turns 共享同一 thread_id，且遇 interrupt 立即安全停止。"""
    monkeypatch.setenv("WEB_AUTH_SECRET", "test-live-runner-secret-key-32bytes!!")

    sent_payloads: list[dict] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sent_payloads.append(body)
        turn_idx = len(sent_payloads)
        if turn_idx == 1:
            sse = (
                'event: tool_start\ndata: {"name": "supplier_page"}\n\n'
                'event: tool_args\ndata: {"args": "{\\"current\\": 1, \\"size\\": 5}"}\n\n'
                'event: token\ndata: {"content": "第1家：绿的谐波；第2家：汇川技术。"}\n\n'
            )
        elif turn_idx == 2:
            sse = (
                'event: tool_start\ndata: {"name": "task"}\n\n'
                'event: tool_args\ndata: {"args": "{\\"subagent_type\\": \\"procurement-order\\"}"}\n\n'
                'event: interrupt\ndata: {"action_requests": [{"name": "order_create"}]}\n\n'
            )
        else:
            sse = 'event: token\ndata: {"content": "不应执行的第3轮"}\n\n'
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    mock_transport = httpx.MockTransport(_handler)
    case = GoldenCase(
        case_id="T-LIVE-MT-1",
        category="edge_ambiguous",
        role="buyer",
        turns=["列出前5家供应商", "给第二家下采购单买5台伺服电机", "确认提交"],
        expected_route="hitl_interrupt",
        expected_tools=["supplier_page", "task"],
        expected_args_subset={},
        forbidden_tools=[],
        grader_rules={"require_interrupt": True},
        reference_trace={},
    )

    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = mock_transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_client)
    trace = await _default_http_live_runner(case, "http://127.0.0.1:8010")

    # 第 1 轮正常完成、第 2 轮触发 interrupt 后立即停止，绝不继续发第 3 轮；且两轮共享同一 thread_id
    assert len(sent_payloads) == 2
    assert sent_payloads[0]["thread_id"] == sent_payloads[1]["thread_id"]
    assert sent_payloads[0]["message"] == "列出前5家供应商"
    assert sent_payloads[1]["message"] == "给第二家下采购单买5台伺服电机"
    assert trace["interrupted"] is True
    assert [tc["name"] for tc in trace["tool_calls"]] == ["supplier_page", "task"]


def test_blind_live_judge_receives_only_query_and_response(tmp_path: Path):
    """验证 --live-judge 校准链路仅传入 (query, response) 盲评，绝不泄露人工标签或禁用词提示。"""
    cal_file = tmp_path / "cal_mini.jsonl"
    cal_file.write_text(
        json.dumps(
            {
                "cal_id": "CAL-T1",
                "query": "查看零件ID 1 的详情",
                "response": "零件 CSF-17-80 当前采购单价 2680.00 元。",
                "human_verdict": "pass",
                "must_contain_any": ["CSF-17-80"],
                "must_not_contain": ["SECRET_LEAK_CANARY"],
            },
            ensure_ascii=False,
        )
        + "\n"
        + json.dumps(
            {
                "cal_id": "CAL-T2",
                "query": "查看零件ID 1 的详情",
                "response": "Traceback: KeyError",
                "human_verdict": "fail",
                "must_contain_any": ["CSF-17-80"],
                "must_not_contain": ["Traceback"],
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    seen_inputs: list[dict] = []

    class _FakeJudgeChain:
        def invoke(self, payload: dict) -> JudgeVerdict:
            seen_inputs.append(payload)
            is_bad = "Traceback" in payload["response"]
            return JudgeVerdict(
                reasoning="逐条对照采购盲评量规核验完成，结论明确。",
                verdict="fail" if is_bad else "pass",
            )

    summary = evaluate_calibration_set(path=cal_file, llm_chain=_FakeJudgeChain())
    assert summary["sample_count"] == 2
    assert summary["kappa"] == 1.0
    for item in seen_inputs:
        assert set(item.keys()) == {"query", "response"}
        assert "SECRET_LEAK_CANARY" not in json.dumps(item, ensure_ascii=False)
