"""写操作幂等键 ContextVar 绑定与恢复测试。"""
from __future__ import annotations

import unittest

from src.agent.middlewares.stock_idempotency import WriteIdempotencyMiddleware
from src.agent.runtime_context import get_current_tool_call_id


class _Request:
    def __init__(self, tool_call):
        self.tool_call = tool_call


class WriteIdempotencyTest(unittest.IsolatedAsyncioTestCase):
    async def test_binds_tool_call_id_during_execution_and_resets_afterwards(self):
        seen_ids: list[str] = []

        async def handler(_request):
            seen_ids.append(get_current_tool_call_id())
            return "ok"

        mw = WriteIdempotencyMiddleware()
        self.assertEqual(get_current_tool_call_id(), "")
        for cid in ("call_a", "call_b"):
            res = await mw.awrap_tool_call(_Request({"name": "order_create", "id": cid, "args": {}}), handler)
            self.assertEqual(res, "ok")
            self.assertEqual(get_current_tool_call_id(), "")
        self.assertEqual(seen_ids, ["call_a", "call_b"])

    def test_sync_wrap_resets_tool_call_id_even_on_exception(self):
        mw = WriteIdempotencyMiddleware()

        def failing_handler(_req):
            self.assertEqual(get_current_tool_call_id(), "call_err")
            raise ValueError("boom")

        with self.assertRaises(ValueError):
            mw.wrap_tool_call(_Request({"name": "inventory_inbound", "id": "call_err", "args": {}}), failing_handler)
        self.assertEqual(get_current_tool_call_id(), "")
