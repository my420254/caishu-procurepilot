"""把同一次入库/出库工具调用的 id 写进 request_id。

模型或框架重试同一次工具调用时，LangChain 会复用 tool_call id。
Go 端用这个 id 做 DTM 屏障，重复请求不再改库存。
两次独立的出入库是两次工具调用，id 不同，库存仍会各改一次。
"""
from typing import Any, Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langgraph.types import Command
from langchain_core.messages import ToolMessage

from ..log_utils import middleware_logger

STOCK_TOOLS = {"inventory_inbound", "inventory_outbound"}


class StockIdempotencyMiddleware(AgentMiddleware):
    """为入库和出库补上稳定的 request_id。"""

    @property
    def name(self) -> str:
        return "StockIdempotencyMiddleware"

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        tool_name = request.tool_call.get("name", "")
        if tool_name not in STOCK_TOOLS:
            return await handler(request)

        call_id = str(request.tool_call.get("id") or "").strip()
        if not call_id:
            return await handler(request)

        args = dict(request.tool_call.get("args") or {})
        previous = args.get("request_id")
        args["request_id"] = call_id
        if previous not in (None, "", call_id):
            middleware_logger.info(
                f"{tool_name} request_id {previous!r} replaced by tool call {call_id}"
            )
        tool_call = {**request.tool_call, "args": args}
        return await handler(request.override(tool_call=tool_call))
