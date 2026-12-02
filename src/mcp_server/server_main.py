"""
MCP Server 入口（官方标准单端点 Streamable HTTP 传输协议 `/mcp` + `/healthz` + 内部 Bearer 鉴权）
"""
from __future__ import annotations

import hmac
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from src.mcp_server.server_config import MCP_HOST, MCP_PATH, MCP_PORT
from src.mcp_server.tools.inventory_tools import register_inventory_tools
from src.mcp_server.tools.order_tools import register_order_tools
from src.mcp_server.tools.parts_tools import register_parts_tools
from src.mcp_server.tools.suppliers_tools import register_supplier_tools

mcp = FastMCP(
    name="ERP-Procurement-MCP",
    instructions="采枢（CaiShu）智能采购协同工作台 MCP 网关，提供供应商、零部件、订单与库存原子查询和写操作能力。",
)

register_supplier_tools(mcp)
register_parts_tools(mcp)
register_order_tools(mcp)
register_inventory_tools(mcp)


@mcp.custom_route("/healthz", methods=["GET"], include_in_schema=False)
async def _healthz(_request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "alive",
            "service": "ERP-Procurement-MCP",
            "transport": "streamable-http",
            "endpoint": MCP_PATH,
        }
    )


class _MCPInternalAuthMiddleware:
    """当配置 MCP_INTERNAL_TOKEN 时强制校验入站 Bearer 令牌（/healthz 免鉴权供容器探针探测）。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path == "/healthz":
            await self.app(scope, receive, send)
            return

        expected = str(os.getenv("MCP_INTERNAL_TOKEN", "") or "").strip()
        if expected:
            auth_val = ""
            for k, v in scope.get("headers") or []:
                if k.lower() == b"authorization":
                    auth_val = v.decode("latin-1").strip()
                    break
            expected_header = f"Bearer {expected}"
            if not hmac.compare_digest(auth_val, expected_header):
                body = json.dumps(
                    {
                        "code": 401,
                        "message": "Unauthorized: missing or invalid MCP_INTERNAL_TOKEN",
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json; charset=utf-8"),
                            (b"content-length", str(len(body)).encode("ascii")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return

        await self.app(scope, receive, send)


def build_mcp_asgi_app():
    """构建挂载 `/mcp` Streamable HTTP 端点、`/healthz` 探针与内部令牌门禁的 ASGI 应用。"""
    return mcp.http_app(
        path=MCP_PATH,
        middleware=[Middleware(_MCPInternalAuthMiddleware)],
        transport="streamable-http",
        host_origin_protection=False,
    )


if __name__ == "__main__":
    import uvicorn

    print(f"Starting MCP Server on {MCP_HOST}:{MCP_PORT}{MCP_PATH} (Streamable HTTP)")
    uvicorn.run(build_mcp_asgi_app(), host=MCP_HOST, port=MCP_PORT)
