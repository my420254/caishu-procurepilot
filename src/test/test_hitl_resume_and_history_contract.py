"""Issue 01 TDD: HITL SSE/State/Resume 契约与会话历史唯一真实源测试。"""
from __future__ import annotations

import json
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.api_view.agent_loader import agent_loader  # noqa: E402
from src.api_view.auth import create_access_token  # noqa: E402
from src.api_view.web_main import app  # noqa: E402

TEST_SECRET = "test-hitl-contract-secret"


@pytest.fixture(autouse=True)
def _enable_test_jwt(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WEB_AUTH_REQUIRED", "true")
    monkeypatch.setenv("WEB_AUTH_SECRET", TEST_SECRET)


@pytest.mark.asyncio
async def test_sse_interrupt_unpacks_action_requests_and_review_configs():
    from src.api_view.api import chat
    from src.agent.backends.sandbox_manager import sandbox_manager

    actions = [
        {
            "name": "order_create",
            "args": {"order_data": '{"orderNumber":"PO-1"}'},
            "description": "创建采购订单 PO-1",
        }
    ]
    review_configs = [
        {
            "action_name": "order_create",
            "allowed_decisions": ["approve", "edit", "reject"],
        }
    ]

    async def fake_stream(**kwargs):
        yield (
            (),
            "values",
            {
                "__interrupt__": [
                    SimpleNamespace(
                        value={
                            "action_requests": actions,
                            "review_configs": review_configs,
                        }
                    )
                ]
            },
        )

    import asyncio

    session = SimpleNamespace(agent=SimpleNamespace(astream=fake_stream), run_lock=asyncio.Lock())
    with ExitStack() as stack:
        stack.enter_context(patch.object(chat.agent_loader, "get_session", AsyncMock(return_value=session)))
        stack.enter_context(patch.object(chat.agent_loader, "get_display_messages", AsyncMock(return_value=[])))
        for name in ["save_display_messages", "save_harness_trace", "save_conversation"]:
            stack.enter_context(patch.object(chat.agent_loader, name, AsyncMock()))
        stack.enter_context(patch.object(sandbox_manager, "acquire_lease", return_value=False))
        chunks = [x async for x in chat.stream_chat_response.__wrapped__("下单", "t-1", "u-1")]

    events = [
        (c.split("\n")[0][7:], json.loads(c.split("\n")[1][6:]))
        for c in chunks
    ]
    intr = [v for k, v in events if k == "interrupt"][0]
    assert intr["interrupt_type"] == "hitl_approval"
    assert intr["tool_name"] == "order_create"
    assert intr["tool_args"] == {"order_data": '{"orderNumber":"PO-1"}'}
    assert intr["action_requests"] == actions
    assert intr["review_configs"] == review_configs
    assert intr["allowed_decisions"] == ["approve", "edit", "reject"]
    assert intr["order_data"] == actions


@pytest.mark.asyncio
async def test_chat_state_passes_role_and_returns_pending_interrupt():
    buyer_a = create_access_token("buyer-a", "采购A", "buyer", secret=TEST_SECRET)
    actions = [{"name": "order_create", "args": {"order_data": "{}"}}]
    fake_state = SimpleNamespace(
        next=("tools",),
        tasks=[
            SimpleNamespace(
                interrupts=[
                    SimpleNamespace(
                        value={
                            "action_requests": actions,
                            "review_configs": [
                                {"action_name": "order_create", "allowed_decisions": ["approve", "edit", "reject"]}
                            ],
                        }
                    )
                ]
            )
        ],
    )
    get_session_mock = AsyncMock(
        return_value=SimpleNamespace(agent=SimpleNamespace(aget_state=AsyncMock(return_value=fake_state)))
    )

    with ExitStack() as stack:
        stack.enter_context(patch.object(agent_loader, "initialize", AsyncMock()))
        stack.enter_context(patch.object(agent_loader, "get_conversation_user_id", AsyncMock(return_value="buyer-a")))
        stack.enter_context(patch.object(agent_loader, "get_session", get_session_mock))

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            res = await client.get(
                "/api/chat/t-state-1/state",
                headers={"Authorization": f"Bearer {buyer_a}"},
            )

    assert res.status_code == 200
    body = res.json()
    assert body["interrupted"] is True
    assert body["interrupt"]["interrupt_type"] == "hitl_approval"
    assert body["interrupt"]["tool_name"] == "order_create"
    assert body["interrupt"]["allowed_decisions"] == ["approve", "edit", "reject"]
    get_session_mock.assert_awaited_once_with("buyer-a", role="buyer")


@pytest.mark.asyncio
async def test_resume_contract_supports_approve_edit_supplement_and_removes_duplicate_history():
    buyer_a = create_access_token("buyer-a", "采购A", "buyer", secret=TEST_SECRET)
    buyer_b = create_access_token("buyer-b", "采购B", "buyer", secret=TEST_SECRET)

    async def fake_stream_resp(**kwargs):
        yield f"event: done\ndata: {json.dumps({'thread_id': kwargs['thread_id'], 'interrupted': False})}\n\n"

    with ExitStack() as stack:
        stack.enter_context(patch.object(agent_loader, "initialize", AsyncMock()))
        stack.enter_context(patch.object(agent_loader, "get_conversation_user_id", AsyncMock(return_value="buyer-a")))
        stack.enter_context(patch("src.api_view.api.chat.stream_chat_response", side_effect=fake_stream_resp))

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. approve
            r_app = await client.post(
                "/api/chat/t-res-1/resume",
                headers={"Authorization": f"Bearer {buyer_a}"},
                json={"resume": {"decisions": [{"type": "approve"}]}},
            )
            assert r_app.status_code == 200

            # 2. edit
            r_edit = await client.post(
                "/api/chat/t-res-1/resume",
                headers={"Authorization": f"Bearer {buyer_a}"},
                json={
                    "resume": {
                        "decisions": [
                            {
                                "type": "edit",
                                "edited_action": {
                                    "name": "order_create",
                                    "args": {"order_data": '{"orderNumber":"PO-EDITED"}'},
                                },
                            }
                        ]
                    }
                },
            )
            assert r_edit.status_code == 200

            # 3. supplement string
            r_sup = await client.post(
                "/api/chat/t-res-1/resume",
                headers={"Authorization": f"Bearer {buyer_a}"},
                json={"resume": "零件ID=1 数量10 单价2680"},
            )
            assert r_sup.status_code == 200

            # 4. cross-tenant resume -> 403
            r_cross = await client.post(
                "/api/chat/t-res-1/resume",
                headers={"Authorization": f"Bearer {buyer_b}"},
                json={"resume": {"decisions": [{"type": "approve"}]}},
            )
            assert r_cross.status_code == 403

            # 5. duplicate /api/chat/{thread_id}/history removed -> 404/405
            r_dup = await client.get(
                "/api/chat/t-res-1/history",
                headers={"Authorization": f"Bearer {buyer_a}"},
            )
            assert r_dup.status_code in {404, 405}


@pytest.mark.asyncio
async def test_save_conversation_preserves_existing_non_default_title():
    executed_sql: list[str] = []

    class _FakeConn:
        def execute(self, sql, params=None):
            executed_sql.append(str(sql))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_pool = MagicMock()
    fake_pool.connection.return_value = _FakeConn()

    with patch.object(agent_loader, "_get_ready_sync_pool", return_value=fake_pool):
        await agent_loader.save_conversation("t-title-1", "buyer-a", "新对话")

    assert executed_sql, "expected SQL execution"
    sql_upper = " ".join(executed_sql[0].upper().split())
    assert "CASE WHEN" in sql_upper
    assert "新对话" in executed_sql[0]
    assert "COALESCE" in sql_upper or "IS NULL" in sql_upper
