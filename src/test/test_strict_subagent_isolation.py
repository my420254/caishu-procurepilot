"""Phase 3 TDD: 严格主从子智能体权限分离、CaMeL 防注入不变量与子图 HITL 闭环测试。"""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from deepagents import create_deep_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent import config as agent_config  # noqa: E402
from src.agent.backends.sandbox_manager import sandbox_manager  # noqa: E402
from src.agent.subagents.loader import (  # noqa: E402
    get_delegation_context_prompt,
    load_subagent_configs,
    resolve_subagent_tools,
)

ALL_38_TOOL_NAMES = (
    tuple(sorted(agent_config.ALL_MCP_TOOLS))
    + (
        "generate_chart",
        "generate_document",
        "generate_table_report",
        "download_sandbox_file",
        "list_sandbox_files",
        "read_memory",
        "remember",
        "list_user_skills",
        "web_search",
        "web_fetch",
        "install_skill",
        "request_order_info",
        "list_skills",
        "read_skill",
        "read_skill_resource",
    )
)


def _fake_tools():
    assert len(ALL_38_TOOL_NAMES) == 38
    return [SimpleNamespace(name=n) for n in ALL_38_TOOL_NAMES]


def test_main_agent_excludes_subagent_exclusive_tools_and_camel_invariant():
    all_tools = _fake_tools()
    configs = load_subagent_configs()
    web_tools = {"web_search", "web_fetch"}

    for role in ("buyer", "approver", "warehouse", "admin"):
        role_tools = agent_config.filter_tools_for_role(all_tools, role)
        main_tools = agent_config.filter_main_agent_tools(role_tools)
        main_names = {t.name for t in main_tools}

        # 主 Agent 物理剥离 9 个子图专属工具
        assert main_names.isdisjoint(agent_config.SUBAGENT_EXCLUSIVE_TOOLS), (
            f"role={role} leaked subagent tools: {main_names & agent_config.SUBAGENT_EXCLUSIVE_TOOLS}"
        )
        # 主 Agent 保留全部 15 个只读 MCP 快查工具
        assert agent_config.MCP_READONLY_TOOLS.issubset(main_names)
        # CaMeL 防注入不变量：主 Agent 不得同时拥有外网抓取与任何写工具
        assert main_names.isdisjoint(web_tools)

        subagents = resolve_subagent_tools(configs, role_tools, role=role)
        for sa in subagents:
            sa_names = {t.name for t in sa["tools"]}
            has_web = not sa_names.isdisjoint(web_tools)
            has_write = not sa_names.isdisjoint(agent_config.MCP_WRITE_TOOLS)
            assert not (has_web and has_write), (
                f"CaMeL violation in {sa['name']} for role={role}: web & write co-exist"
            )


def test_role_aware_subagent_pruning_and_yaml_completeness():
    all_tools = _fake_tools()
    configs = load_subagent_configs()

    # 1. warehouse 自动不挂载 procurement-order，也不注入其委派协议
    wh_role_tools = agent_config.filter_tools_for_role(all_tools, "warehouse")
    wh_subs = resolve_subagent_tools(configs, wh_role_tools, role="warehouse")
    wh_sub_names = [s["name"] for s in wh_subs]
    assert wh_sub_names == ["procurement-analyst"]
    wh_analyst_tools = {t.name for t in wh_subs[0]["tools"]}
    assert wh_analyst_tools.isdisjoint({"web_search", "web_fetch"} | agent_config.MCP_WRITE_TOOLS)
    active_wh_configs = [c for c in configs if c["name"] in wh_sub_names]
    assert "procurement-order" not in get_delegation_context_prompt(active_wh_configs)

    # 2. buyer 挂载 2 个子代理；analyst 完整覆盖 15 只读 + 7 专属（0 写）；order 的 interrupt_on 不含 order_update_status
    buyer_role_tools = agent_config.filter_tools_for_role(all_tools, "buyer")
    buyer_subs = {s["name"]: s for s in resolve_subagent_tools(configs, buyer_role_tools, role="buyer")}
    assert set(buyer_subs.keys()) == {"procurement-analyst", "procurement-order"}

    analyst_names = {t.name for t in buyer_subs["procurement-analyst"]["tools"]}
    expected_analyst = agent_config.MCP_READONLY_TOOLS | {
        "generate_chart",
        "generate_document",
        "generate_table_report",
        "download_sandbox_file",
        "list_sandbox_files",
        "web_search",
        "web_fetch",
    }
    assert expected_analyst.issubset(analyst_names)
    assert analyst_names.isdisjoint(agent_config.MCP_WRITE_TOOLS | {"request_order_info", "install_skill"})

    order_names = {t.name for t in buyer_subs["procurement-order"]["tools"]}
    assert {"order_create", "order_update", "request_order_info", "order_search", "order_statistics"}.issubset(order_names)
    assert order_names.isdisjoint({"web_search", "web_fetch", "generate_chart", "generate_document", "generate_table_report"})
    assert set(buyer_subs["procurement-order"]["interrupt_on"].keys()) == {"order_create", "order_update"}

    # 3. approver / admin 的 procurement-order 含 order_update_status
    for priv_role in ("approver", "admin"):
        priv_tools = agent_config.filter_tools_for_role(all_tools, priv_role)
        priv_subs = {s["name"]: s for s in resolve_subagent_tools(configs, priv_tools, role=priv_role)}
        assert "order_update_status" in priv_subs["procurement-order"]["interrupt_on"]


@pytest.mark.asyncio
async def test_subgraph_hitl_interrupt_saves_toolcalls_recovers_state_and_resumes():
    from src.api_view.api import chat

    executed_orders: list[str] = []

    @tool
    def order_create(order_data: str) -> str:
        """创建采购订单。"""
        executed_orders.append(order_data)
        return json.dumps({"code": 200, "data": {"orderNumber": "PO-SUB-TEST"}}, ensure_ascii=False)

    class _FakeModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    main_model = _FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "task",
                        "args": {"subagent_type": "procurement-order", "description": "创建 PO-SUB-TEST"},
                        "id": "call_task_sub_1",
                    }
                ],
            ),
            AIMessage(content="主Agent已收到订单回执：PO-SUB-TEST 创建成功。"),
        ]
    )
    sub_model = _FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "order_create",
                        "args": {"order_data": '{"orderNumber":"PO-SUB-TEST"}'},
                        "id": "call_oc_sub_1",
                    }
                ],
            ),
            AIMessage(content="子Agent确认 PO-SUB-TEST 创建成功。"),
        ]
    )

    saver = InMemorySaver()
    graph = create_deep_agent(
        model=main_model,
        tools=[],
        subagents=[
            {
                "name": "procurement-order",
                "description": "订单专家",
                "system_prompt": "你是订单专家",
                "model": sub_model,
                "tools": [order_create],
                "interrupt_on": {"order_create": {"allowed_decisions": ["approve", "edit", "reject"]}},
            }
        ],
        checkpointer=saver,
    )

    session = SimpleNamespace(agent=graph, run_lock=asyncio.Lock())
    saved_display: list[list] = []

    async def fake_save_display(_tid, msgs):
        saved_display.append(msgs)

    with ExitStack() as stack:
        stack.enter_context(patch.object(chat.agent_loader, "get_session", AsyncMock(return_value=session)))
        stack.enter_context(patch.object(chat.agent_loader, "get_display_messages", AsyncMock(return_value=[])))
        stack.enter_context(patch.object(chat.agent_loader, "save_display_messages", AsyncMock(side_effect=fake_save_display)))
        stack.enter_context(patch.object(chat.agent_loader, "save_harness_trace", AsyncMock()))
        stack.enter_context(patch.object(chat.agent_loader, "save_conversation", AsyncMock()))
        stack.enter_context(patch.object(sandbox_manager, "acquire_lease", return_value=False))

        # 1. 首轮触发子图 interrupt
        chunks_1 = [
            x
            async for x in chat.stream_chat_response.__wrapped__(
                "帮我创建订单 PO-SUB-TEST", "t-sub-loop", "buyer-a"
            )
        ]
        events_1 = [(c.split("\n")[0][7:], json.loads(c.split("\n")[1][6:])) for c in chunks_1]
        intr = [v for k, v in events_1 if k == "interrupt"]
        assert intr and intr[0]["tool_name"] == "order_create"
        assert executed_orders == []
        # 即使无前导纯文本，toolCalls 也必须落库
        assert saved_display and saved_display[-1]
        assert saved_display[-1][-1]["toolCalls"], "tool_calls_buffer must be persisted on subgraph interrupt"

        # 2. aget_state(subgraphs=True) 与嵌套 task.state 恢复校验
        snap = await graph.aget_state({"configurable": {"thread_id": "t-sub-loop"}}, subgraphs=True)
        extracted = chat._extract_interrupt_from_state(snap)
        assert extracted is not None and extracted["tool_name"] == "order_create"

        nested_mock_state = SimpleNamespace(
            next=("tools",),
            tasks=[
                SimpleNamespace(
                    interrupts=[],
                    state=SimpleNamespace(
                        tasks=[
                            SimpleNamespace(
                                interrupts=[
                                    SimpleNamespace(
                                        value={
                                            "action_requests": [{"name": "order_create", "args": {"order_data": "{}"}}],
                                            "review_configs": [{"action_name": "order_create", "allowed_decisions": ["approve", "reject"]}],
                                        }
                                    )
                                ]
                            )
                        ]
                    ),
                )
            ],
        )
        nested_extracted = chat._extract_interrupt_from_state(nested_mock_state)
        assert nested_extracted is not None and nested_extracted["tool_name"] == "order_create"

        # 3. Resume 批准后子图执行 order_create 并返回主图总结
        chunks_2 = [
            x
            async for x in chat.stream_chat_response.__wrapped__(
                "",
                "t-sub-loop",
                "buyer-a",
                resume_data={"decisions": [{"type": "approve"}]},
            )
        ]
        events_2 = [(c.split("\n")[0][7:], json.loads(c.split("\n")[1][6:])) for c in chunks_2]
        assert any(k == "done" and v.get("interrupted") is False for k, v in events_2)
        assert len(executed_orders) == 1
