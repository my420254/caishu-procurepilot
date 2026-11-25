"""出入库工具调用必须带上稳定的 request_id。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.middlewares.stock_idempotency import StockIdempotencyMiddleware


class _Request:
    def __init__(self, tool_call):
        self.tool_call = tool_call

    def override(self, **overrides):
        return _Request(overrides["tool_call"])


class StockIdempotencyTest(unittest.IsolatedAsyncioTestCase):
    async def test_retry_id_replaces_model_request_id(self):
        seen = {}

        async def handler(request):
            seen["args"] = request.tool_call["args"]
            seen["id"] = request.tool_call["id"]
            return "ok"

        request = _Request({
            "name": "inventory_outbound",
            "id": "call_same",
            "args": {"part_id": 1, "quantity": 2, "request_id": "model-made"},
        })
        result = await StockIdempotencyMiddleware().awrap_tool_call(request, handler)
        self.assertEqual(result, "ok")
        self.assertEqual(seen["args"]["request_id"], "call_same")
        self.assertEqual(seen["args"]["quantity"], 2)
        self.assertEqual(request.tool_call["args"]["request_id"], "model-made")

    async def test_second_call_keeps_its_own_id(self):
        seen = []

        async def handler(request):
            seen.append(request.tool_call["args"]["request_id"])
            return "ok"

        middleware = StockIdempotencyMiddleware()
        for call_id in ("call_a", "call_b"):
            await middleware.awrap_tool_call(
                _Request({"name": "inventory_inbound", "id": call_id, "args": {"part_id": 1, "quantity": 1}}),
                handler,
            )
        self.assertEqual(seen, ["call_a", "call_b"])

    async def test_other_tools_are_unchanged(self):
        seen = {}

        async def handler(request):
            seen["args"] = request.tool_call["args"]
            return "ok"

        request = _Request({"name": "order_create", "id": "call_x", "args": {"order_data": "{}"}})
        await StockIdempotencyMiddleware().awrap_tool_call(request, handler)
        self.assertNotIn("request_id", seen["args"])


if __name__ == "__main__":
    unittest.main()
