"""TDD suite for Issue 04: ToolLoopGuardMiddleware (main + subagents), tight 12/12 call limits,
AGENTS.md dedup, review.max_iterations=1, and expanded plain_lookup.
"""
from __future__ import annotations

import asyncio
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool

from src.agent import config as agent_config
from src.agent.harness import load_harness_config
from src.agent.review_policy import plain_lookup
from src.agent.subagents.loader import load_subagent_configs, resolve_subagent_tools


class _ToolModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def test_c_loop_guard_01_duplicate_and_error_cutoff_in_real_graph():
    """C-LOOP-GUARD-01: Identical args (even reordered keys) blocked on 2nd call; consecutive errors blocked after 2."""
    from src.agent.middlewares.tool_loop_guard import ToolLoopGuardMiddleware

    call_log: list[dict] = []

    @tool
    def probe_tool(a: int, b: str) -> str:
        """Probe tool."""
        call_log.append({"a": a, "b": b})
        return json_ok(a, b)

    def json_ok(a, b):
        return f'{{"success": true, "a": {a}, "b": "{b}"}}'

    # Turn 1: two calls with identical semantic args (dict key order differs), then final answer
    model = _ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "probe_tool", "args": {"a": 1, "b": "x"}, "id": "c1"}]),
        AIMessage(content="", tool_calls=[{"name": "probe_tool", "args": {"b": "x", "a": 1}, "id": "c2"}]),
        AIMessage(content="done"),
    ])
    guard = ToolLoopGuardMiddleware(max_calls_per_tool=4, max_consecutive_errors=2)
    agent = create_agent(model=model, tools=[probe_tool], middleware=[guard])
    res = agent.invoke({"messages": [HumanMessage(content="turn 1")]})
    assert len(call_log) == 1
    tool_msgs = [m for m in res["messages"] if getattr(m, "type", "") == "tool"]
    assert any("loop_blocked" in str(m.content) for m in tool_msgs)

    # New turn resets counters: same args work once again
    model2 = _ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "probe_tool", "args": {"a": 1, "b": "x"}, "id": "c3"}]),
        AIMessage(content="turn 2 done"),
    ])
    agent2 = create_agent(model=model2, tools=[probe_tool], middleware=[guard])
    agent2.invoke({"messages": [HumanMessage(content="turn 2")]})
    assert len(call_log) == 2

    # Consecutive error cutoff after 2 errors (async graph)
    err_calls = []

    @tool
    def failing_tool(q: str) -> str:
        """Failing tool."""
        err_calls.append(q)
        return '{"success": false, "error": "timeout"}'

    model_err = _ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "failing_tool", "args": {"q": "1"}, "id": "e1"}]),
        AIMessage(content="", tool_calls=[{"name": "failing_tool", "args": {"q": "2"}, "id": "e2"}]),
        AIMessage(content="", tool_calls=[{"name": "failing_tool", "args": {"q": "3"}, "id": "e3"}]),
        AIMessage(content="stopped"),
    ])
    agent_err = create_agent(model=model_err, tools=[failing_tool], middleware=[guard])
    asyncio.run(agent_err.ainvoke({"messages": [HumanMessage(content="err turn")]}))
    assert len(err_calls) == 2


def test_c_loop_guard_01_subagent_and_config_hardening():
    """Subagents mount ToolLoopGuardMiddleware; limits are 12/12; max_iterations=1; plain_lookup expanded."""
    from src.agent.middlewares.tool_loop_guard import ToolLoopGuardMiddleware

    assert agent_config.MAX_MODEL_CALLS <= 12
    assert agent_config.MAX_TOOL_CALLS <= 12

    hcfg = load_harness_config()
    assert hcfg["review"]["max_iterations"] == 1

    assert plain_lookup("列出前5家供应商") is True
    assert plain_lookup("查看零件1详情") is True
    assert plain_lookup("对比两家供应商并给出建议") is False

    # Subagents include ToolLoopGuardMiddleware
    configs = load_subagent_configs()
    resolved = resolve_subagent_tools(configs, [])
    assert len(resolved) >= 2
    for spec in resolved:
        assert any(isinstance(m, ToolLoopGuardMiddleware) for m in spec.get("middleware", [])), (
            f"Subagent {spec['name']} missing ToolLoopGuardMiddleware"
        )
