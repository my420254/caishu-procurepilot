"""MCP Streamable HTTP (/mcp) 契约、原生 Header 隐式注入、401 令牌门禁与超长结果瘦身测试。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastmcp import FastMCP
from langgraph.store.memory import InMemoryStore
from mcp.types import CallToolResult, TextContent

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
async def test_all_23_tools_hide_internal_identity_and_idempotency_params():
    """23 个原子工具 Schema 中严禁暴露 created_by / operator_id / request_id 系统内部参数。"""
    from src.mcp_server.http_base import compact_json

    tools = await _collect_mcp_tools()
    assert len(tools) == 23

    forbidden_internal_params = {"created_by", "operator_id", "request_id"}
    for name, tool in tools.items():
        props = set(((getattr(tool, "parameters", None) or {}).get("properties") or {}).keys())
        leaked = props & forbidden_internal_params
        assert not leaked, f"Tool {name} leaked internal system params to LLM schema: {leaked}"

    sample = {
        "code": 200,
        "message": "success",
        "data": {
            "records": [
                {"id": i, "partCode": f"CSF-17-{i}", "name": "谐波减速机", "purchasePrice": 2680.0}
                for i in range(1, 11)
            ],
            "total": 10,
        },
    }
    indented = json.dumps(sample, ensure_ascii=False, indent=2)
    compacted = compact_json(sample)
    assert "\n" not in compacted
    assert (len(indented) - len(compacted)) / len(indented) >= 0.18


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

        res_empty = json.loads(await order_create(order_number="PO-BAD-1", items=[]))
        assert res_empty["code"] == 400
        mock_client.post.assert_not_called()

        res_qty = json.loads(
            await order_create(
                order_number="PO-BAD-2",
                items=[{"part_id": 1, "quantity": 0, "unit_price": 10.0}],
            )
        )
        assert res_qty["code"] == 400
        mock_client.post.assert_not_called()

        res_price = json.loads(
            await order_create(
                order_number="PO-BAD-3",
                items=[{"part_id": 1, "quantity": 2, "unit_price": -5.0}],
            )
        )
        assert res_price["code"] == 400
        mock_client.post.assert_not_called()

        res_upd = json.loads(await order_update(id=1, items=[]))
        assert res_upd["code"] == 400
        mock_client.put.assert_not_called()

        mock_client.post.return_value = {"code": 200, "message": "success", "data": {"id": 99}}
        with patch(
            "src.mcp_server.tools.order_tools.current_mcp_request_context",
            return_value=("buyer-1", "req-123", {}),
        ):
            ok_raw = await order_create(
                order_number="PO-OK-1",
                items=[OrderItemInput(part_id=1, quantity=3, unit_price=100.5)],
            )
        assert "\n" not in ok_raw
        ok_res = json.loads(ok_raw)
        assert ok_res["code"] == 200
        call_kwargs = mock_client.post.call_args.kwargs
        assert call_kwargs["json_data"]["totalAmount"] == pytest.approx(301.5)
        assert call_kwargs["json_data"]["createdBy"] == "buyer-1"
        assert call_kwargs["user_id"] == "buyer-1"
        assert call_kwargs["idempotency_key"] == "req-123"


@pytest.mark.asyncio
async def test_streamable_http_healthz_and_internal_token_auth_gate(monkeypatch: pytest.MonkeyPatch):
    """验证 /healthz 免鉴权返回 200，而配置 MCP_INTERNAL_TOKEN 时 /mcp 严格拦截无令牌/错令牌请求返回 401。"""
    from src.mcp_server.server_main import build_mcp_asgi_app

    monkeypatch.setenv("MCP_INTERNAL_TOKEN", "mcp-zero-trust-secret-token-2026")
    app = build_mcp_asgi_app()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://mcp-internal:9000") as client:
        # 1. /healthz 无需令牌即可存活探测
        r_health = await client.get("/healthz")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "alive"

        # 2. /mcp 缺少令牌 -> 401
        r_no_auth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r_no_auth.status_code == 401

        # 3. /mcp 错误令牌 -> 401
        r_bad_auth = await client.post(
            "/mcp",
            headers={"Authorization": "Bearer wrong-token"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_bad_auth.status_code == 401


@pytest.mark.asyncio
async def test_mcp_interceptor_injects_headers_offloads_oversized_payload_and_wraps_errors(
    monkeypatch: pytest.MonkeyPatch,
):
    """验证原生 ToolCallInterceptor 自动注入可信请求头、截断超长分页结果并语义化封装底层异常。"""
    from langchain_mcp_adapters.interceptors import MCPToolCallRequest
    from src.agent import config as agent_config
    from src.agent.runtime_context import (
        bind_runtime,
        bind_tool_call_context,
        reset_runtime,
        reset_tool_call_context,
    )
    from src.agent.tools.mcp_client import (
        MAX_MCP_TOOL_OUTPUT_CHARS,
        erp_tool_call_interceptor,
    )

    assert agent_config.MCP_HTTP_URL.endswith("/mcp")
    assert not hasattr(agent_config, "MCP_SSE_URL")

    monkeypatch.setenv("MCP_INTERNAL_TOKEN", "internal-token-xyz-123456")
    store = InMemoryStore()
    rt_tok = bind_runtime("buyer_zhang", store)
    tc_tok = bind_tool_call_context("call_idem_7788")
    try:
        captured_headers: dict[str, str] = {}

        # 1. 正常超长 JSON 分页返回 -> Header 注入 + 超长体积保护
        huge_records = [
            {"id": i, "partCode": f"CSF-17-{i:04d}", "description": "精密减速机长文本参数说明" * 20}
            for i in range(1, 80)
        ]
        huge_json = json.dumps(
            {"code": 200, "message": "success", "data": {"records": huge_records, "total": 79}},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        assert len(huge_json) > MAX_MCP_TOOL_OUTPUT_CHARS

        async def _fake_handler(req: MCPToolCallRequest) -> CallToolResult:
            captured_headers.update(req.headers or {})
            return CallToolResult(content=[TextContent(type="text", text=huge_json)], isError=False)

        req = MCPToolCallRequest(name="part_page", args={"current": 1, "size": 80}, server_name="erp")
        res = await erp_tool_call_interceptor(req, _fake_handler)

        assert captured_headers["X-User-Id"] == "buyer_zhang"
        assert captured_headers["X-Idempotency-Key"] == "call_idem_7788"
        assert captured_headers["Authorization"] == "Bearer internal-token-xyz-123456"

        out_text = res.content[0].text
        assert len(out_text) <= MAX_MCP_TOOL_OUTPUT_CHARS
        parsed = json.loads(out_text)
        assert parsed["truncated"] is True
        assert parsed["total_records"] == 79
        assert len(parsed["data"]["records"]) < 79

        # 2. 底层网络断连 -> 转为语义化中文 JSON 错误而非裸堆栈
        async def _boom_handler(req: MCPToolCallRequest) -> CallToolResult:
            raise httpx.ConnectError("All connection attempts failed")

        err_res = await erp_tool_call_interceptor(req, _boom_handler)
        assert err_res.isError is True
        err_payload = json.loads(err_res.content[0].text)
        assert err_payload["code"] == 503
        assert "part_page" in err_payload["message"]
    finally:
        reset_tool_call_context(tc_tok)
        reset_runtime(rt_tok)


@pytest.mark.asyncio
async def test_business_code_lookup_and_erp_http_client_header_forwarding(monkeypatch: pytest.MonkeyPatch):
    from src.mcp_server.http_base import ERPHttpClient
    from src.mcp_server.tools.order_tools import register_order_tools
    from src.mcp_server.tools.parts_tools import register_parts_tools

    mcp = FastMCP("test-code-lookup")
    register_parts_tools(mcp)
    register_order_tools(mcp)
    tools = {t.name: t for t in await mcp.list_tools()}
    part_get = tools["part_get"].fn
    order_get = tools["order_get"].fn

    with (
        patch("src.mcp_server.tools.parts_tools.erp_client") as mock_parts_client,
        patch("src.mcp_server.tools.order_tools.erp_client") as mock_order_client,
    ):
        mock_parts_client.get = AsyncMock(
            return_value={
                "code": 200,
                "data": {"records": [{"id": 1, "partCode": "CSF-17-80", "name": "谐波减速机"}]},
            }
        )
        res_part = json.loads(await part_get(part_code="CSF-17-80"))
        assert res_part["code"] == 200
        assert res_part["data"]["partCode"] == "CSF-17-80"

        mock_order_client.get = AsyncMock(
            return_value={
                "code": 200,
                "data": {"records": [{"id": 12, "orderNumber": "PO-202606-001", "totalAmount": 500.0}]},
            }
        )
        res_order = json.loads(await order_get(order_number="PO-202606-001"))
        assert res_order["code"] == 200
        assert res_order["data"]["orderNumber"] == "PO-202606-001"

    monkeypatch.setenv("ERP_API_TOKEN", "erp-secret-xyz")
    client = ERPHttpClient()
    with patch(
        "src.mcp_server.http_base.current_mcp_request_context",
        return_value=("approver_chen", "idem-hdr-99", {"X-Trace-Id": "trace-abc-123"}),
    ):
        headers = client._build_headers()
    assert headers["X-Idempotency-Key"] == "idem-hdr-99"
    assert headers["X-User-Id"] == "approver_chen"
    assert headers["X-Trace-Id"] == "trace-abc-123"
    assert headers["Authorization"] == "Bearer erp-secret-xyz"
