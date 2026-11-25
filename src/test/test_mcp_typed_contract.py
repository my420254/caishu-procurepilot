"""Issue 04 契约与边界测试：23 个原子 MCP 工具强类型参数、业务编码查询、紧凑 JSON 与幂等头透传。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastmcp import FastMCP

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def _collect_mcp_tools() -> dict[str, object]:
    from src.mcp_server.tools.inventory_tools import register_inventory_tools
    from src.mcp_server.tools.order_tools import register_order_tools
    from src.mcp_server.tools.parts_tools import register_parts_tools
    from src.mcp_server.tools.suppliers_tools import register_supplier_tools

    mcp = FastMCP("test-erp-contract")
    register_parts_tools(mcp)
    register_inventory_tools(mcp)
    register_supplier_tools(mcp)
    register_order_tools(mcp)
    return {t.name: t for t in await mcp.list_tools()}


@pytest.mark.asyncio
async def test_all_23_atomic_tools_registered_and_compact_json_reduces_size():
    from src.mcp_server.http_base import compact_json

    tools = await _collect_mcp_tools()
    assert len(tools) == 23

    sample = {
        "code": 200,
        "message": "success",
        "data": {
            "records": [
                {
                    "id": i,
                    "partCode": f"PT-00{i}",
                    "name": "谐波减速机",
                    "purchasePrice": 1250.0,
                }
                for i in range(1, 11)
            ],
            "total": 10,
        },
    }
    indented = json.dumps(sample, ensure_ascii=False, indent=2)
    compacted = compact_json(sample)
    assert "\n" not in compacted
    reduction = (len(indented) - len(compacted)) / len(indented)
    assert reduction >= 0.18


@pytest.mark.asyncio
async def test_order_create_and_update_typed_validation_rejects_bad_inputs():
    from src.mcp_server.tools.order_tools import OrderItemInput, register_order_tools

    mcp = FastMCP("test-order-validation")
    register_order_tools(mcp)
    tools = {t.name: t for t in await mcp.list_tools()}
    order_create = tools["order_create"].fn
    order_update = tools["order_update"].fn

    with patch("src.mcp_server.tools.order_tools.erp_client") as mock_client:
        mock_client.post = AsyncMock()
        mock_client.put = AsyncMock()

        # 1. Empty items -> 400, 0 HTTP calls
        res_empty = json.loads(await order_create(order_number="PO-BAD-1", items=[]))
        assert res_empty["code"] == 400
        mock_client.post.assert_not_called()

        # 2. quantity <= 0 -> 400, 0 HTTP calls
        res_qty = json.loads(
            await order_create(
                order_number="PO-BAD-2",
                items=[{"part_id": 1, "quantity": 0, "unit_price": 10.0}],
            )
        )
        assert res_qty["code"] == 400
        mock_client.post.assert_not_called()

        # 3. negative unit_price -> 400, 0 HTTP calls
        res_price = json.loads(
            await order_create(
                order_number="PO-BAD-3",
                items=[{"part_id": 1, "quantity": 2, "unit_price": -5.0}],
            )
        )
        assert res_price["code"] == 400
        mock_client.post.assert_not_called()

        # 4. order_update invalid -> 400, 0 HTTP calls
        res_upd = json.loads(await order_update(id=1, items=[]))
        assert res_upd["code"] == 400
        mock_client.put.assert_not_called()

        # 5. Valid OrderItemInput auto-computes totalAmount and calls ERP
        mock_client.post.return_value = {"code": 200, "message": "success", "data": {"id": 99}}
        ok_raw = await order_create(
            order_number="PO-OK-1",
            items=[OrderItemInput(part_id=1, quantity=3, unit_price=100.5)],
            request_id="req-123",
            created_by="buyer-1",
        )
        assert "\n" not in ok_raw
        ok_res = json.loads(ok_raw)
        assert ok_res["code"] == 200
        call_kwargs = mock_client.post.call_args.kwargs
        assert call_kwargs["json_data"]["totalAmount"] == pytest.approx(301.5)
        assert call_kwargs["json_data"]["createdBy"] == "buyer-1"
        assert call_kwargs["idempotency_key"] == "req-123"


@pytest.mark.asyncio
async def test_business_code_lookup_for_part_query_and_order_get():
    from src.mcp_server.tools.order_tools import register_order_tools
    from src.mcp_server.tools.parts_tools import register_parts_tools

    mcp = FastMCP("test-code-lookup")
    register_parts_tools(mcp)
    register_order_tools(mcp)
    tools = {t.name: t for t in await mcp.list_tools()}
    part_query = tools["part_query"].fn
    order_get = tools["order_get"].fn

    with (
        patch("src.mcp_server.tools.parts_tools.erp_client") as mock_parts_client,
        patch("src.mcp_server.tools.order_tools.erp_client") as mock_order_client,
    ):
        mock_parts_client.get = AsyncMock(
            return_value={
                "code": 200,
                "data": {"records": [{"id": 7, "partCode": "PT-HAR-01", "name": "谐波减速机"}]},
            }
        )
        res_part = json.loads(await part_query(part_code="PT-HAR-01"))
        assert res_part["code"] == 200
        assert res_part["data"]["partCode"] == "PT-HAR-01"

        mock_order_client.get = AsyncMock(
            return_value={
                "code": 200,
                "data": {"records": [{"id": 12, "orderNumber": "PO-2026-001", "totalAmount": 500.0}]},
            }
        )
        res_order = json.loads(await order_get(order_number="PO-2026-001"))
        assert res_order["code"] == 200
        assert res_order["data"]["orderNumber"] == "PO-2026-001"


@pytest.mark.asyncio
async def test_erp_http_client_headers_and_connection_error_handling(monkeypatch: pytest.MonkeyPatch):
    from src.mcp_server.http_base import ERPHttpClient

    monkeypatch.setenv("ERP_API_TOKEN", "erp-secret-xyz")
    client = ERPHttpClient()
    headers = client._build_headers(idempotency_key="idem-001", user_id="buyer-01")
    assert headers["X-Idempotency-Key"] == "idem-001"
    assert headers["X-User-Id"] == "buyer-01"
    assert headers["Authorization"] == "Bearer erp-secret-xyz"

    with patch.object(client.client, "request", AsyncMock(side_effect=httpx.ConnectError("Connection refused"))):
        res = await client.get("/api/inventory/warning")
        assert res["code"] == 503
        assert "Connection refused" in res["message"]


@pytest.mark.asyncio
async def test_write_idempotency_middleware_covers_order_create_and_stock():
    from src.agent.middlewares.stock_idempotency import WriteIdempotencyMiddleware

    class _Req:
        def __init__(self, tool_call):
            self.tool_call = tool_call

        def override(self, **kw):
            return _Req(kw["tool_call"])

    seen = {}

    async def handler(req):
        seen[req.tool_call["name"]] = req.tool_call["args"]
        return "ok"

    mw = WriteIdempotencyMiddleware()
    await mw.awrap_tool_call(
        _Req({"name": "order_create", "id": "call_ord_1", "args": {"order_number": "PO-1", "items": []}}),
        handler,
    )
    assert seen["order_create"]["request_id"] == "call_ord_1"

    await mw.awrap_tool_call(
        _Req({"name": "part_query", "id": "call_pq_1", "args": {"id": 1}}),
        handler,
    )
    assert "request_id" not in seen["part_query"]
