"""Ticket 03 行为契约测试：提示词统一命名、去建议冲突、岗位动态能力裁剪、分析专员自适应输出与单跳免审快路。"""
from __future__ import annotations

import pytest
from langchain_core.messages import HumanMessage

from src.agent.harness import HarnessPhaseMiddleware, load_harness_config, should_use_grader
from src.agent.memory import prompts as prompt_mod
from src.agent.review_policy import ReviewPolicy, plain_lookup
from src.agent.subagents.loader import load_subagent_configs, resolve_subagent_tools


def test_prompts_unify_caishu_naming_and_eliminate_advice_contradictions():
    """验证主从提示词统一「采枢（CaiShu）— 智能采购协同工作台」口径，彻底消除建议左右互搏与死数字示例。"""
    assert hasattr(prompt_mod, "build_main_system_prompt")
    buyer_prompt = prompt_mod.build_main_system_prompt(
        user_id="u_buyer",
        username="张采购",
        role="buyer",
        warm_memory="（暂无）",
    )
    assert "采枢（CaiShu）— 智能采购协同工作台" in buyer_prompt

    forbidden_phrases = (
        "企业级 AI 采购副驾驶",
        "Copilot",
        "ProcurePilot",
        "36 家供应商",
        "从 URL 下载并安装 Skill",
        "主动提供相关建议",
        "- 提供下一步建议",
    )
    for phrase in forbidden_phrases:
        assert phrase not in buyer_prompt, f"Forbidden legacy/contradictory phrase still in prompt: {phrase}"

    # 明确包含“仅在用户要求时才给建议”的一致性规则
    assert "仅当用户明确要求" in buyer_prompt


def test_role_scoped_main_prompt_hides_unauthorized_capabilities():
    """验证 warehouse 角色提示词只展示仓储与只读分析能力，绝不宣称可创建采购单或抓公网网页。"""
    wh_prompt = prompt_mod.build_main_system_prompt(
        user_id="u_wh",
        username="王仓管",
        role="warehouse",
        warm_memory="（暂无）",
    )
    assert "入库" in wh_prompt and "出库" in wh_prompt and "库存预警" in wh_prompt
    for leaked in ("创建采购订单", "procurement-order", "web_search", "web_fetch", "搜索行业信息和市场价格"):
        assert leaked not in wh_prompt, f"Warehouse prompt leaked unauthorized capability: {leaked}"

    buyer_prompt = prompt_mod.build_main_system_prompt(
        user_id="u_buyer",
        username="张采购",
        role="buyer",
        warm_memory="（暂无）",
    )
    assert "procurement-order" in buyer_prompt
    assert "procurement-analyst" in buyer_prompt


def test_procurement_analyst_prompt_is_adaptive_without_rigid_five_section_lock():
    """验证 procurement-analyst 按需自适应输出，取消不画图或缺五段即判不合格返工的死锁规则。"""
    configs = load_subagent_configs()
    resolved = {s["name"]: s for s in resolve_subagent_tools(configs, [])}
    analyst_prompt = resolved["procurement-analyst"]["system_prompt"]

    assert "缺失任一 section 将被视为不合格并触发返工" not in analyst_prompt
    assert "严格包含以下部分" not in analyst_prompt
    assert "仅当用户明确要求" in analyst_prompt


@pytest.mark.parametrize(
    "query",
    [
        "查看零件ID 1 的详情",
        "查一下 CSF-17-80 的单价和规格",
        "查一下当前库存预警",
        "查看供应商 ID 2 的信用评级",
        "查看采购单 PO-202606-001 当前状态",
        "搜索谐波减速机零件列表",
        "列出前5家供应商",
    ],
)
def test_single_hop_deterministic_read_queries_skip_grader(query: str):
    """验证单跳确定性只读查询在 should_use_grader 与 ReviewPolicy 中均直接 SKIP 零审查开销。"""
    cfg = load_harness_config()
    assert "jev_min_confidence" not in cfg.get("review", {})
    assert "router_provider" not in cfg.get("review", {})

    msgs = [HumanMessage(content=query)]
    assert plain_lookup(query) is True
    assert should_use_grader(msgs, cfg) is False

    out = ReviewPolicy(cfg).start({"messages": msgs})
    assert out["review_decision"]["decision"] == "skip"
    assert not out.get("rubric")


@pytest.mark.parametrize(
    "query",
    [
        "对比绿的谐波和汇川技术的报价并画柱状图",
        "查询库存预警并给出低于安全库存的补货建议",
        "导出本季度采购缺货分析报告",
        "帮我创建一张采购订单，买 5 台 CSF-17-80",
        "审批通过订单 ID 12",
        "给零件 1 办理入库 10 件",
    ],
)
def test_multi_step_analysis_write_and_advice_queries_trigger_review(query: str):
    """验证多步对比分析、画图导出、要建议及写操作请求均正常进入 REVIEW。"""
    cfg = load_harness_config()
    msgs = [HumanMessage(content=query)]
    assert plain_lookup(query) is False
    assert should_use_grader(msgs, cfg) is True

    mw = HarnessPhaseMiddleware(config=cfg)
    out = mw.before_agent({"messages": msgs}, None)
    assert out["review_decision"]["decision"] == "review"
    assert bool(out.get("rubric"))
