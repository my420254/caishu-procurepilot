"""P7 真实 PostgreSQL 统一持久化集成测试（Store / AsyncPostgresSaver / AgentLoader）。"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import TypedDict

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.store.base import GetOp, PutOp
from langgraph.types import Command, interrupt
from psycopg_pool import AsyncConnectionPool

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.api_view.agent_loader import AgentLoader
from src.api_view.postgres_store import PostgresKVStore
from src.api_view.web_config import (
    close_pg_pool,
    ensure_agent_tables,
    get_pg_pool,
    get_postgres_dsn,
)


def test_postgres_kv_store_crud_isolation_and_filter():
    pool = get_pg_pool()
    ensure_agent_tables(pool)
    store = PostgresKVStore(pool=pool, ensure_schema=False)

    tag = uuid.uuid4().hex[:8]
    ns_alice = ("p7_test_skills", f"alice_{tag}")
    ns_alice2 = ("p7_test_skills", f"alice_{tag}2")

    try:
        # 1. put / get / strict prefix isolation (alice vs alice2)
        store.put(ns_alice, "k1", {"lang": "python", "tier": "warm"})
        store.put(ns_alice2, "k1", {"lang": "go", "tier": "cold"})

        item = store.get(ns_alice, "k1")
        assert item is not None
        assert item.value == {"lang": "python", "tier": "warm"}

        alice_items = store.search(("p7_test_skills", f"alice_{tag}"))
        assert len(alice_items) == 1
        assert alice_items[0].namespace == ns_alice

        # 2. JSONB filter & list_namespaces
        filtered = store.search(("p7_test_skills",), filter={"lang": "go"})
        assert [i.namespace for i in filtered] == [ns_alice2]

        namespaces = store.list_namespaces(prefix=("p7_test_skills", f"alice_{tag}"))
        assert namespaces == [ns_alice]

        # 3. batch & delete
        batch_res = store.batch(
            [
                PutOp(namespace=ns_alice, key="k2", value={"lang": "rust"}),
                GetOp(namespace=ns_alice, key="k2"),
            ]
        )
        assert batch_res[1] is not None and batch_res[1].value == {"lang": "rust"}

        store.delete(ns_alice, "k1")
        assert store.get(ns_alice, "k1") is None
    finally:
        with pool.connection() as conn:
            conn.execute(
                "DELETE FROM agent_kv_store WHERE namespace[1] = 'p7_test_skills'"
            )


@pytest.mark.asyncio
async def test_langgraph_async_postgres_saver_cross_instance_hitl_resume():
    class _ApprovalState(TypedDict):
        order_id: str
        decision: str

    def _ask_approval(state: _ApprovalState):
        decision = interrupt({"order_id": state["order_id"], "action": "order_create"})
        return {"decision": str(decision)}

    dsn = get_postgres_dsn()
    thread_id = f"p7_test_hitl_{uuid.uuid4().hex[:10]}"

    pool1 = AsyncConnectionPool(
        conninfo=dsn,
        min_size=1,
        max_size=4,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0},
    )
    pool2 = AsyncConnectionPool(
        conninfo=dsn,
        min_size=1,
        max_size=4,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0},
    )
    await pool1.open()
    await pool2.open()
    try:
        saver1 = AsyncPostgresSaver(pool1)
        await saver1.setup()

        builder = StateGraph(_ApprovalState)
        builder.add_node("approve", _ask_approval)
        builder.add_edge(START, "approve")
        builder.add_edge("approve", END)

        # 实例 1 执行并触发 interrupt 挂起持久化到 PG
        graph1 = builder.compile(checkpointer=saver1)
        cfg = {"configurable": {"thread_id": thread_id}}
        paused = await graph1.ainvoke({"order_id": "PO-P7-001", "decision": ""}, cfg)
        assert "__interrupt__" in paused

        # 模拟重启 / 跨副本：使用全新 AsyncPostgresSaver 实例 2 恢复
        saver2 = AsyncPostgresSaver(pool2)
        graph2 = builder.compile(checkpointer=saver2)
        state = await graph2.aget_state(cfg)
        assert bool(state.next)

        resumed = await graph2.ainvoke(Command(resume="approved_by_manager"), cfg)
        assert resumed["decision"] == "approved_by_manager"
        final_state = await graph2.aget_state(cfg)
        assert not final_state.next
    finally:
        sync_pool = get_pg_pool()
        with sync_pool.connection() as conn:
            for tbl in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                conn.execute(f"DELETE FROM {tbl} WHERE thread_id = %s", (thread_id,))
        await pool1.close()
        await pool2.close()


@pytest.mark.asyncio
async def test_agent_loader_postgres_conversation_and_trace_crud():
    loader = AgentLoader()
    thread_id = f"p7_test_conv_{uuid.uuid4().hex[:10]}"
    user_id = f"p7_test_user_{uuid.uuid4().hex[:8]}"

    try:
        await loader.initialize()
        await loader.save_conversation(thread_id, user_id, "P7 测试会话")
        assert await loader.get_conversation_user_id(thread_id) == user_id

        convs = await loader.get_conversations(user_id)
        assert len(convs) == 1
        assert convs[0]["thread_id"] == thread_id
        assert convs[0]["title"] == "P7 测试会话"

        msgs = [{"id": "m1", "role": "user", "content": "查减速机库存"}]
        await loader.save_display_messages(thread_id, msgs)
        assert await loader.get_display_messages(thread_id) == msgs

        await loader.save_harness_trace(thread_id, [{"phase": "planning", "ok": True}])

        await loader.delete_conversation(thread_id)
        assert await loader.get_conversation_user_id(thread_id) is None
        assert await loader.get_display_messages(thread_id) == []
    finally:
        await loader.delete_conversation(thread_id)
        await close_pg_pool()
