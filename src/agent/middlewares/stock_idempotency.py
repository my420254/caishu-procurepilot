"""写操作幂等键（X-Idempotency-Key）与操作人身份（SoD）服务端可信注入中间件。"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from ..runtime_context import bind_tool_call_context, reset_tool_call_context

WRITE_IDEMPOTENT_TOOLS = frozenset({
    "order_create",
    "order_update",
    "order_update_status",
    "inventory_inbound",
    "inventory_outbound",
    "part_create",
    "supplier_create",
    "supplier_update_status",
})


class WriteIdempotencyMiddleware(AgentMiddleware):
    """在写工具执行期间将稳定的 tool_call_id 绑定到请求级 ContextVar，供 MCP 转接层注入 HTTP Header。"""

    @property
    def name(self) -> str:
        return "WriteIdempotencyMiddleware"

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        call_id = str(request.tool_call.get("id") or "").strip()
        tok = bind_tool_call_context(call_id)
        try:
            return handler(request)
        finally:
            reset_tool_call_context(tok)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        call_id = str(request.tool_call.get("id") or "").strip()
        tok = bind_tool_call_context(call_id)
        try:
            return await handler(request)
        finally:
            reset_tool_call_context(tok)
