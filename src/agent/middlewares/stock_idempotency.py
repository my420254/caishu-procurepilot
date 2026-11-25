"""为写工具自动注入稳定的 request_id 幂等键，并透传当前操作人身份用于 SoD 校验。

模型或框架重试同一次工具调用时，LangChain 会复用 tool_call id。
"""
from typing import Any, Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from ..log_utils import middleware_logger
from ..runtime_context import get_current_user_id

STOCK_TOOLS = {"inventory_inbound", "inventory_outbound"}
WRITE_IDEMPOTENT_TOOLS = {"order_create", "inventory_inbound", "inventory_outbound"}


class StockIdempotencyMiddleware(AgentMiddleware):
    """为入库和出库补上稳定的 request_id（向后兼容旧符号）。"""

    _target_tools = STOCK_TOOLS
    _inject_sod_identity = False

    @property
    def name(self) -> str:
        return "StockIdempotencyMiddleware"

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        tool_name = request.tool_call.get("name", "")
        args = dict(request.tool_call.get("args") or {})
        modified = False

        if tool_name in self._target_tools:
            call_id = str(request.tool_call.get("id") or "").strip()
            if call_id:
                previous = args.get("request_id")
                args["request_id"] = call_id
                modified = True
                if previous not in (None, "", call_id):
                    middleware_logger.info(
                        f"{tool_name} request_id {previous!r} replaced by tool call {call_id}"
                    )

        if self._inject_sod_identity and tool_name == "order_create":
            uid = get_current_user_id()
            if uid:
                args["created_by"] = uid
                modified = True
        elif self._inject_sod_identity and tool_name == "order_update_status":
            uid = get_current_user_id()
            if uid:
                args["operator_id"] = uid
                modified = True

        if not modified:
            return await handler(request)

        tool_call = {**request.tool_call, "args": args}
        return await handler(request.override(tool_call=tool_call))


class WriteIdempotencyMiddleware(StockIdempotencyMiddleware):
    """覆盖 order_create / inventory_inbound / inventory_outbound 的写幂等与 SoD 身份透传中间件。"""

    _target_tools = WRITE_IDEMPOTENT_TOOLS
    _inject_sod_identity = True

    @property
    def name(self) -> str:
        return "WriteIdempotencyMiddleware"
