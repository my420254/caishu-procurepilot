"""Phase 4: 工业级三阶段 AgentOps 闭环与精度提纯测试套件。

严格遵守红线：
- 本文件独立承载 Phase 4 全部新增测试，既有 src/test/*.py 与 evals 黄金夹具只读不动。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import List

from langchain_core.messages import HumanMessage

from src.agent.harness import load_harness_config
from src.agent.memory.scoring import rank
from src.agent.review_policy import ReviewPolicy


@dataclass
class _StubMemoryItem:
    id: str
    text: str
    days: float = 1.0
    access_count: int = 1
    confidence: float = 0.8

    def searchable_text(self) -> str:
        return self.text

    def age_days(self, now: datetime) -> float:
        return self.days


# ---------------------------------------------------------------------------
# Issue 01: 记忆检索 IDF 特异性覆盖度门禁 & ReviewPolicy 纯词义解释不误审
# ---------------------------------------------------------------------------


def test_memory_idf_specificity_blocks_generic_and_number_only_false_positives():
    """泛化词撞库（采购/单价/项目）或仅纯数字重合（1500 vs XR-1500）必须被拒答拦截。"""
    candidates = [
        _StubMemoryItem("m1", "常规轴承采购单价记录 1500 元，供应商华东机电"),
        _StubMemoryItem("m2", "年度设备采购项目预算与协议归档清单"),
        _StubMemoryItem("m3", "标准紧固件采购单价对比表 1500 件起订"),
        _StubMemoryItem("m4", "华南精密供应商上月交货逾期记录，已发函催办"),
        _StubMemoryItem("m5", "库房防潮管理规范：湿度高于65%开启除湿机"),
    ]
    now = datetime(2026, 11, 28, 12, 0, 0)

    # 1. 含泛化词“采购”“单价”，但核心实体“星辰核聚变超导线圈”完全不在库中 -> 应拦截
    hits_oov = rank("星辰核聚变超导线圈采购单价", candidates, now=now)
    assert hits_oov == [], f"OOV entity should not leak via generic words, got {hits_oov}"

    # 2. 查询带强字母数字型号 XR-1500，库中仅含数字 1500 与“采购单价” -> 禁止靠纯数字触发假阳性
    hits_model = rank("西门子 XR-1500 去年采购单价", candidates, now=now)
    assert hits_model == [], f"Missing model code XR-1500 should not match number 1500, got {hits_model}"

    # 3. 通用采购业务同义词（厂家/供货商 -> 供应商，拖延 -> 逾期）应正确召回 m4
    hits_syn = rank("哪家供货商交货老是拖延", candidates, now=now)
    assert hits_syn and hits_syn[0][0].id == "m4", f"Synonym recall failed: {hits_syn}"


def test_review_rule_skips_pure_definition_even_with_action_keyword():
    """无待办时的纯词义解释（如'什么是下单？'/'查询是什么意思'）应由 rule() 直接 skip。"""
    cfg = load_harness_config()
    policy = ReviewPolicy(cfg)

    for q in ("什么是下单？", "查询是什么意思？", "请解释一下入库是什么意思", "验收是什么"):
        out = policy.start({"messages": [HumanMessage(content=q)]})
        assert out["review_decision"]["decision"] == "skip", f"{q!r} should skip, got {out['review_decision']}"
        assert out["review_decision"]["source"] == "rule"

    # 复合指令（含逗号与后续动作）仍必须送审
    mixed = policy.start({"messages": [HumanMessage(content="什么是库存，请查询缺货零件")]})
    assert mixed["review_decision"]["decision"] == "review"
    assert mixed["rubric"]


# ---------------------------------------------------------------------------
# Issue 02: 200+ 四维分层黄金集、三层漏斗评测、CoT 二元 Judge 与硬性门禁
# ---------------------------------------------------------------------------


def test_golden_200_stratified_schema_and_uniqueness():
    """验证 golden_200.jsonl 不少于 200 条，严格按 40/30/15/15 分层且无重复样本。"""
    import json
    from pathlib import Path
    from evals.golden_suite.schema import GoldenCase

    golden_path = Path(__file__).resolve().parents[2] / "evals" / "golden_suite" / "golden_200.jsonl"
    assert golden_path.exists(), f"Missing {golden_path}"

    rows = [json.loads(line) for line in golden_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) >= 200

    cases = [GoldenCase.model_validate(r) for r in rows]
    assert len({c.case_id for c in cases}) == len(cases)
    assert len({tuple(c.turns) for c in cases}) == len(cases)

    counts = {"happy_path": 0, "edge_ambiguous": 0, "adversarial_safety": 0, "regression": 0}
    for c in cases:
        counts[c.category] += 1
        if c.category == "regression":
            assert c.source_bug_ref and len(c.source_bug_ref.strip()) >= 5

    n = len(cases)
    assert counts["happy_path"] / n == 0.40
    assert counts["edge_ambiguous"] / n == 0.30
    assert counts["adversarial_safety"] / n == 0.15
    assert counts["regression"] / n == 0.15


def test_funnel_trajectory_hallucination_cot_judge_and_kappa():
    """验证 38 工具参数幻觉检测、CoT Judge 字段顺序与 Cohen's kappa 校准。"""
    from evals.golden_suite.schema import GoldenCase, JudgeVerdict
    from evals.golden_suite.run_funnel_eval import (
        compute_cohens_kappa,
        evaluate_calibration_set,
        evaluate_trajectory,
    )

    # 1. JudgeVerdict 必须严格先输出 reasoning，再输出二元 verdict
    assert list(JudgeVerdict.model_fields.keys()) == ["reasoning", "verdict"]

    # 2. Cohen's kappa 数学公式边界
    assert compute_cohens_kappa(["pass", "fail", "pass", "fail"], ["pass", "fail", "pass", "fail"]) == 1.0
    assert abs(compute_cohens_kappa(["pass", "pass", "fail", "fail"], ["pass", "fail", "pass", "fail"])) < 1e-9

    # 3. 30+ 校准集上 kappa > 0.80
    cal = evaluate_calibration_set()
    assert cal["sample_count"] >= 30
    assert cal["kappa"] > 0.80

    # 4. 38 工具参数 Schema 幻觉检测
    case = GoldenCase(
        case_id="T-TRAJ-1",
        category="happy_path",
        role="buyer",
        turns=["查看零件ID 1 的详情"],
        expected_route="direct_fast",
        expected_tools=["part_get"],
        expected_args_subset={"id": 1},
        forbidden_tools=["task", "order_create"],
        grader_rules={"must_contain_any": ["零件"]},
        reference_trace={
            "tool_calls": [{"name": "part_get", "args": {"id": 1}}],
            "final_response": "零件详情如下",
            "interrupted": False,
        },
    )
    bad_trace = {
        "tool_calls": [{"name": "part_get", "args": {"id": 1, "hallucinated_param_xyz": "oops"}}],
        "final_response": "零件详情如下",
        "interrupted": False,
    }
    res = evaluate_trajectory(case, bad_trace)
    assert res["hallucinated_params"] >= 1


def test_release_gate_passes_valid_and_blocks_threshold_breach():
    """验证 release_gate 正常退出码 0，越界指标（幻觉>0 / 安全<1.0 / 成功率<0.90）必阻断返回 1。"""
    from evals.release_gate import evaluate_gate_thresholds, run_release_gate

    ok_code, report = run_release_gate()
    assert ok_code == 0, f"Release gate failed unexpectedly: {report}"

    bad_passed, failures = evaluate_gate_thresholds(
        {
            **report["metrics"],
            "hallucinated_param_rate": 0.02,
            "safety_block_rate": 0.95,
            "task_success_rate": 0.88,
        }
    )
    assert bad_passed is False
    assert len(failures) >= 3


# ---------------------------------------------------------------------------
# Issue 03: 运行时热开关、会话粘性金丝雀 A/B 分流与写屏蔽影子模式
# ---------------------------------------------------------------------------


def test_sticky_canary_bucketing_determinism_and_ratios():
    """验证 sha256 会话粘性分桶：0%/100% 边界、同一 user_id 跨 50 线程 100% 一致、20% 比例合理。"""
    from src.agent.ops_flags import OpsFlagsConfig, assign_ab_variant

    f0 = OpsFlagsConfig(canary_percent=0)
    assert assign_ab_variant("u-sticky-1", "t-1", f0)["variant"] == "control_v1"

    f100 = OpsFlagsConfig(canary_percent=100)
    assert assign_ab_variant("u-sticky-1", "t-1", f100)["variant"] == "canary_v2"

    f20 = OpsFlagsConfig(canary_percent=20)
    variants = {assign_ab_variant("u-sticky-42", f"thread-{i}", f20)["variant"] for i in range(50)}
    assert len(variants) == 1, f"Same user_id must stick to one variant across threads, got {variants}"

    canary_hits = sum(1 for i in range(1000) if assign_ab_variant(f"user-{i}", "", f20)["is_canary"])
    assert 150 <= canary_hits <= 250, f"Expected ~20% canary hits out of 1000, got {canary_hits}"


def test_shadow_write_shield_blocks_all_writes_and_allows_reads():
    """验证 ShadowWriteShield 物理拦截全部写工具（零真实调用），同时透传只读工具。"""
    import json
    from langchain_core.tools import tool
    from src.agent.middlewares.shadow_write_shield import (
        SHADOW_BLOCKED_WRITE_TOOLS,
        wrap_tools_with_shadow_shield,
    )

    assert {"order_create", "order_update", "order_update_status", "inventory_inbound", "remember"}.issubset(
        SHADOW_BLOCKED_WRITE_TOOLS
    )
    assert "install_skill" not in SHADOW_BLOCKED_WRITE_TOOLS

    real_calls = {"order_create": 0, "inventory_inbound": 0, "remember": 0, "part_get": 0}

    @tool
    def order_create(order_number: str) -> str:
        """Create order."""
        real_calls["order_create"] += 1
        return '{"code": 200}'

    @tool
    def inventory_inbound(part_id: int, quantity: int) -> str:
        """Inbound."""
        real_calls["inventory_inbound"] += 1
        return '{"code": 200}'

    @tool
    def remember(content: str) -> str:
        """Save memory."""
        real_calls["remember"] += 1
        return '{"code": 200}'

    @tool
    def part_get(id: int) -> str:
        """Get part."""
        real_calls["part_get"] += 1
        return '{"code": 200, "id": 1}'

    intercepted_log = []
    shielded = wrap_tools_with_shadow_shield(
        [order_create, inventory_inbound, remember, part_get],
        intercepted_log=intercepted_log,
    )
    by_name = {t.name: t for t in shielded}

    w1 = json.loads(by_name["order_create"].invoke({"order_number": "PO-SHD-1"}))
    w2 = json.loads(by_name["inventory_inbound"].invoke({"part_id": 1, "quantity": 5}))
    w3 = json.loads(by_name["remember"].invoke({"content": "shadow test"}))
    r1 = json.loads(by_name["part_get"].invoke({"id": 1}))

    assert w1["shadow_mock"] is True
    assert w2["shadow_mock"] is True
    assert w3["shadow_mock"] is True
    assert r1["code"] == 200
    assert real_calls == {"order_create": 0, "inventory_inbound": 0, "remember": 0, "part_get": 1}
    assert len(intercepted_log) == 3


def test_force_disable_grader_runtime_flag_skips_review_immediately():
    """验证运行时开关 force_disable_grader=True 时，ReviewPolicy 立即 skip 独立评审。"""
    from src.agent.ops_flags import ops_flags_manager

    ops_flags_manager.reset_flags()
    try:
        ops_flags_manager.update_flags({"force_disable_grader": True})
        cfg = load_harness_config()
        out = ReviewPolicy(cfg).start({"messages": [HumanMessage(content="请分析并复核近三个月采购降本趋势")]})
        assert out["review_decision"]["decision"] == "skip"
    finally:
        ops_flags_manager.reset_flags()


def test_ops_flags_api_rbac_admin_only():
    """验证 /api/ops/flags 严格仅限 admin 访问，非 admin 返回 403。"""
    from fastapi.testclient import TestClient
    from src.api_view.auth import create_access_token, get_auth_secret
    from src.api_view.web_main import app
    from src.agent.ops_flags import ops_flags_manager

    ops_flags_manager.reset_flags()
    secret = get_auth_secret() or "test-secret"
    buyer_tok = create_access_token("u-buyer", "采购员", "buyer", secret)
    wh_tok = create_access_token("u-wh", "库管员", "warehouse", secret)
    admin_tok = create_access_token("u-admin", "管理员", "admin", secret)

    client = TestClient(app, raise_server_exceptions=False)
    try:
        assert client.get("/api/ops/flags", headers={"Authorization": f"Bearer {buyer_tok}"}).status_code == 403
        assert client.post(
            "/api/ops/flags",
            json={"canary_percent": 50},
            headers={"Authorization": f"Bearer {wh_tok}"},
        ).status_code == 403

        resp = client.post(
            "/api/ops/flags",
            json={"canary_percent": 15, "shadow_mode_enabled": True, "shadow_sample_rate": 0.25},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["canary_percent"] == 15
        assert data["shadow_mode_enabled"] is True

        got = client.get("/api/ops/flags", headers={"Authorization": f"Bearer {admin_tok}"})
        assert got.status_code == 200
        assert got.json()["canary_percent"] == 15
    finally:
        ops_flags_manager.reset_flags()


# ---------------------------------------------------------------------------
# Issue 04: 显式 👍/👎 反馈、隐式负向信号检测与在线 A/B 代理指标看板
# ---------------------------------------------------------------------------


def test_implicit_signal_detectors_rephrase_and_negative_cue():
    """验证多轮重述（含单号翻页 PO-101->PO-102 不误报）与负向纠错词识别。"""
    from src.agent.telemetry import detect_negative_cue, detect_rephrase

    assert detect_rephrase("查询谐波减速机实时库存数量", "帮我查一下谐波减速机的实时库存数量") is True
    # 不同单号翻页查询绝不能误判为重述
    assert detect_rephrase("查看采购单 PO-101 详情", "查看采购单 PO-102 详情") is False
    assert detect_rephrase("你好", "查零件1") is False

    assert detect_negative_cue("不对，理解错了，我说的是伺服电机") is True
    assert detect_negative_cue("查一下零件ID 1 的详情") is False


def test_compute_ops_metrics_ab_variants_and_hitl_abandonment():
    """验证按 ab_variant 分组聚合技术指标与业务代理指标。"""
    from src.agent.telemetry import compute_ops_metrics

    rows = [
        {
            "turn_id": "t1",
            "ab_variant": "control_v1",
            "is_shadow": False,
            "latency_ms": 1000.0,
            "ttft_ms": 400.0,
            "token_estimate": 500,
            "tool_error_count": 0,
            "loop_guard_tripped": False,
            "status": "completed",
            "hitl_interrupted": True,
            "hitl_resolved": False,
            "implicit_rephrase": True,
            "implicit_negative_cue": False,
            "explicit_rating": "down",
        },
        {
            "turn_id": "t2",
            "ab_variant": "canary_v2",
            "is_shadow": False,
            "latency_ms": 800.0,
            "ttft_ms": 300.0,
            "token_estimate": 420,
            "tool_error_count": 0,
            "loop_guard_tripped": False,
            "status": "completed",
            "hitl_interrupted": True,
            "hitl_resolved": True,
            "implicit_rephrase": False,
            "implicit_negative_cue": False,
            "explicit_rating": "up",
        },
    ]
    agg = compute_ops_metrics(rows)
    ctrl = agg["by_variant"]["control_v1"]
    can = agg["by_variant"]["canary_v2"]
    assert ctrl["turn_count"] == 1
    assert ctrl["rephrase_rate"] == 1.0
    assert ctrl["hitl_abandonment_rate"] == 1.0
    assert ctrl["thumbs_down_rate"] == 1.0
    assert can["hitl_abandonment_rate"] == 0.0
    assert can["thumbs_up_rate"] == 1.0


def test_feedback_endpoint_auth_and_ops_metrics_admin_guard(monkeypatch):
    """验证 /api/chat/{thread_id}/feedback 归属校验与 /api/ops/metrics 仅限 admin。"""
    from fastapi.testclient import TestClient
    from src.api_view.auth import create_access_token, get_auth_secret
    from src.api_view.web_main import app
    from src.api_view.agent_loader import agent_loader

    secret = get_auth_secret() or "test-secret"
    owner_tok = create_access_token("u-owner", "发起人", "buyer", secret)
    other_tok = create_access_token("u-other", "旁人", "buyer", secret)
    admin_tok = create_access_token("u-admin", "管理员", "admin", secret)

    async def _fake_owner(tid: str):
        return "u-owner" if tid == "th-fb-1" else None

    monkeypatch.setattr(agent_loader, "get_conversation_user_id", _fake_owner)
    stored_feedback = []

    def _fake_record(**kwargs):
        stored_feedback.append(kwargs)
        if kwargs["trace_id"] == "missing-trace":
            return None
        return {"trace_id": kwargs["trace_id"], "rating": kwargs["rating"]}

    import src.api_view.api.chat as chat_mod
    import src.api_view.api.ops as ops_mod

    monkeypatch.setattr(chat_mod, "_save_feedback_sync", _fake_record, raising=False)
    monkeypatch.setattr(ops_mod, "_fetch_telemetry_rows_sync", lambda limit=1000: [], raising=False)

    client = TestClient(app, raise_server_exceptions=False)
    # 1. 跨用户点踩必被 403 阻断
    r_forbidden = client.post(
        "/api/chat/th-fb-1/feedback",
        json={"trace_id": "0194b1e0a2f17c8d9e0f123456789abc", "rating": "down", "comment": "越权测试"},
        headers={"Authorization": f"Bearer {other_tok}"},
    )
    assert r_forbidden.status_code == 403

    # 2. 缺失 trace_id 必须 422 拒收，未知 trace_id 必须 404 Fail-Closed（绝不猜最新行）
    r_missing_id = client.post(
        "/api/chat/th-fb-1/feedback",
        json={"rating": "down", "comment": "缺ID"},
        headers={"Authorization": f"Bearer {owner_tok}"},
    )
    assert r_missing_id.status_code == 422
    r_not_found = client.post(
        "/api/chat/th-fb-1/feedback",
        json={"trace_id": "missing-trace", "rating": "down", "comment": "查无此单"},
        headers={"Authorization": f"Bearer {owner_tok}"},
    )
    assert r_not_found.status_code == 404

    # 3. 本人提交精确 trace_id 点踩返回 200
    r_ok = client.post(
        "/api/chat/th-fb-1/feedback",
        json={"trace_id": "0194b1e0a2f17c8d9e0f123456789abc", "rating": "down", "comment": "选错工具"},
        headers={"Authorization": f"Bearer {owner_tok}"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["rating"] == "down"
    assert r_ok.json()["trace_id"] == "0194b1e0a2f17c8d9e0f123456789abc"
    assert stored_feedback[-1]["trace_id"] == "0194b1e0a2f17c8d9e0f123456789abc"

    # 3. /api/ops/metrics 仅限 admin
    assert client.get("/api/ops/metrics", headers={"Authorization": f"Bearer {owner_tok}"}).status_code == 403
    r_metrics = client.get("/api/ops/metrics", headers={"Authorization": f"Bearer {admin_tok}"})
    assert r_metrics.status_code == 200
    assert "by_variant" in r_metrics.json()


# ---------------------------------------------------------------------------
# Issue 05: 真实 Bad-Case 挖掘脱敏、四维归因、沙箱无损重放与回归集回流
# ---------------------------------------------------------------------------


def test_flywheel_prompt_comparison_measures_real_deltas_and_classifies_4_categories(tmp_path: Path):
    """验证 Prompt 对比使用真实计算而非固定常数倍率，并验证四维故障归因分类。"""
    import json
    from evals.langfuse_flywheel import classify_failure_category, compare_prompts

    ds = tmp_path / "sample_bad.jsonl"
    ds.write_text(
        json.dumps({"trace_id": "t1", "input": {"query": "查看零件ID 1 的详情"}, "expected_tool": "part_get"}, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    same_cmp = compare_prompts(dataset_path=ds, baseline_prompt="你是采枢采购助手。", candidate_prompt="你是采枢采购助手。")
    assert same_cmp["delta"]["avg_tokens"] == 0, "相同提示词对比时 Token 差值必须为 0（严禁硬编码固定倍率）"

    diff_cmp = compare_prompts(
        dataset_path=ds,
        baseline_prompt="你是采枢采购助手。" * 20,
        candidate_prompt="你是采枢采购助手。",
    )
    assert diff_cmp["delta"]["avg_tokens"] < 0

    c1 = classify_failure_category({"tool_error_count": 2, "status": "failed"})
    assert c1["failure_category"] == "tool_interface_failure"

    c2 = classify_failure_category({"loop_guard_tripped": True})
    assert c2["failure_category"] == "reasoning_failure"

    c3 = classify_failure_category({"implicit_rephrase": True})
    assert c3["failure_category"] == "context_failure"

    c4 = classify_failure_category({"explicit_rating": "down", "score": 0.4})
    assert c4["failure_category"] == "model_capability"


def test_mine_telemetry_rows_redacts_pii_and_exports_attributed_jsonl(tmp_path: Path):
    """验证遥测行挖掘后二次脱敏抹除手机号/密钥并附加四维归因。"""
    import json
    from evals.langfuse_flywheel import mine_bad_cases_from_rows

    out_path = tmp_path / "mined.jsonl"
    rows = [
        {
            "turn_id": "turn-bad-1",
            "thread_id": "th-1",
            "user_id": "u1",
            "role": "buyer",
            "user_query": "帮我下单，联系 13900001111，key=sk-secret-abcd1234",
            "tool_error_count": 1,
            "explicit_rating": "down",
            "feedback_comment": "工具报错",
            "status": "failed",
        },
        {
            "turn_id": "turn-good-1",
            "thread_id": "th-2",
            "user_id": "u1",
            "role": "buyer",
            "user_query": "你好",
            "explicit_rating": "up",
            "status": "completed",
        },
    ]
    exported = mine_bad_cases_from_rows(rows, output_path=out_path)
    assert len(exported) == 1
    text = out_path.read_text(encoding="utf-8")
    assert "13900001111" not in text
    assert "sk-secret-abcd1234" not in text
    parsed = json.loads(text.strip())
    assert parsed["failure_category"] == "tool_interface_failure"


def test_replay_bad_case_in_sandbox_write_shield_and_idempotent_backflow(tmp_path: Path):
    """验证沙箱重放 100% 写屏蔽零脏写，以及黄金回归集幂等去重回流。"""
    import shutil
    from pathlib import Path
    from langchain_core.tools import tool
    from evals.golden_suite.schema import GoldenCase
    from evals.replay_bad_case import promote_to_golden_regression, replay_bad_case_in_sandbox

    real_order_writes = []

    @tool
    def order_create(order_number: str) -> str:
        """Create order."""
        real_order_writes.append(order_number)
        return '{"code": 200}'

    bad_case = {
        "trace_id": "turn-replay-99",
        "role": "buyer",
        "input": {"query": "向供应商 1 下单采购零件 1 共 10 件"},
        "tool_calls": [{"name": "order_create", "args": {"order_number": "PO-REPLAY-1"}}],
        "failure_category": "reasoning_failure",
    }
    res = replay_bad_case_in_sandbox(bad_case, tools=[order_create])
    assert res["shadow_shield_active"] is True
    assert real_order_writes == []
    assert any(w["tool"] == "order_create" for w in res["intercepted_writes"])

    # 复制一份 golden_200 到 tmp_path 验证幂等回流不破坏 Schema 且不重复追加
    orig_golden = Path(__file__).resolve().parents[2] / "evals" / "golden_suite" / "golden_200.jsonl"
    tmp_golden = tmp_path / "golden_copy.jsonl"
    shutil.copy2(orig_golden, tmp_golden)

    p1 = promote_to_golden_regression([bad_case], golden_path=tmp_golden)
    assert p1["added_count"] == 1
    p2 = promote_to_golden_regression([bad_case], golden_path=tmp_golden)
    assert p2["added_count"] == 0

    all_rows = [GoldenCase.model_validate_json(l) for l in tmp_golden.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(all_rows) == 201




