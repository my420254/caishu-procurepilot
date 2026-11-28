"""工具调用防死循环与同参重复熔断中间件（主代理与子代理通用，纯 State 无副作用实现）。

核心防护（直接基于 LangGraph state["messages"] 本轮历史，天然协程/线程/并发安全）：
1. 同一轮内完全相同的 (tool_name, canonical_json_args) 重复调用第 2 次直接短路阻断；
2. 同一轮内同一工具累计调用超过 max_calls_per_tool（默认 4）次直接短路阻断；
3. 同一轮内同一工具连续报错达到 max_consecutive_errors（默认 2）次后直接短路阻断。
"""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from ..log_utils import middleware_logger
from ..review_policy import turn_start


def _canonical_args(args: Any) -> str:
    try:
        return json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        return repr(args)


def _is_error_message(msg: ToolMessage) -> bool:
    if getattr(msg, "status", "") == "error":
        return True
    content = getattr(msg, "content", "")
    if not isinstance(content, str):
        return False
    stripped = content.lstrip()
    if stripped.startswith(("错误:", "错误：", "Error:", "error:", "不支持", "图表生成失败", "图表生成异常")):
        return True
    try:
        data = json.loads(content)
        if isinstance(data, dict) and (data.get("success") is False or bool(data.get("error"))):
            return True
    except (ValueError, TypeError):
        pass
    return False


class ToolLoopGuardMiddleware(AgentMiddleware):
    """防止模型对同一参数或故障工具陷入无限重试的硬熔断中间件。"""

    def __init__(self, max_calls_per_tool: int = 4, max_consecutive_errors: int = 2):
        self.max_calls_per_tool = max_calls_per_tool
        self.max_consecutive_errors = max_consecutive_errors

    @property
    def name(self) -> str:
        return "ToolLoopGuardMiddleware"

    def _scan_turn_history(
        self, request: ToolCallRequest
    ) -> tuple[set[tuple[str, str]], dict[str, int], dict[str, int]]:
        state = request.state if isinstance(request.state, dict) else {}
        messages = state.get("messages") or []
        start_idx = turn_start(messages) if messages else 0
        turn_msgs = messages[start_idx:]

        current_call_id = str(request.tool_call.get("id") or "")
        seen_calls: set[tuple[str, str]] = set()
        per_tool_counts: dict[str, int] = {}
        consecutive_errors: dict[str, int] = {}

        # 收集本轮已经返回结果的 ToolMessage，按 tool_call_id 索引，跳过被我们自己短路拦截的占位消息或如实计入失败
        tool_results_by_id: dict[str, ToolMessage] = {}
        for m in turn_msgs:
            if getattr(m, "type", "") == "tool" and isinstance(m, ToolMessage):
                tc_id = str(getattr(m, "tool_call_id", "") or "")
                if tc_id:
                    tool_results_by_id[tc_id] = m

        stop_scanning = False
        for m in turn_msgs:
            if stop_scanning:
                break
            for call in getattr(m, "tool_calls", []) or []:
                cid = str(call.get("id") or "")
                if current_call_id and cid == current_call_id:
                    stop_scanning = True
                    break
                cname = str(call.get("name") or "")
                cargs = _canonical_args(call.get("args"))
                seen_calls.add((cname, cargs))
                per_tool_counts[cname] = per_tool_counts.get(cname, 0) + 1

                res_msg = tool_results_by_id.get(cid)
                if res_msg is not None:
                    if _is_error_message(res_msg):
                        consecutive_errors[cname] = consecutive_errors.get(cname, 0) + 1
                    else:
                        consecutive_errors[cname] = 0

        return seen_calls, per_tool_counts, consecutive_errors

    def _check_before_call(self, request: ToolCallRequest) -> ToolMessage | None:
        tool_name = str(request.tool_call.get("name") or "")
        call_id = str(request.tool_call.get("id") or "blocked")
        args_key = _canonical_args(request.tool_call.get("args"))

        seen_calls, per_tool_counts, consecutive_errors = self._scan_turn_history(request)

        if (tool_name, args_key) in seen_calls:
            middleware_logger.warning(f"LoopGuard blocked duplicate call: {tool_name}")
            return ToolMessage(
                tool_call_id=call_id,
                name=tool_name,
                content=json.dumps(
                    {
                        "success": False,
                        "loop_blocked": True,
                        "error": f"工具 {tool_name} 已使用完全相同的参数调用过，禁止重复调用。请直接使用前次结果或修正参数；若前次已失败，请直接向用户说明原因。",
                    },
                    ensure_ascii=False,
                ),
            )

        err_cnt = consecutive_errors.get(tool_name, 0)
        if err_cnt >= self.max_consecutive_errors:
            middleware_logger.warning(
                f"LoopGuard blocked failing tool {tool_name} after {err_cnt} errors"
            )
            return ToolMessage(
                tool_call_id=call_id,
                name=tool_name,
                content=json.dumps(
                    {
                        "success": False,
                        "loop_blocked": True,
                        "error": f"工具 {tool_name} 连续失败已达 {err_cnt} 次，已熔断停止重试。请基于已有证据作答或如实向用户报告失败原因。",
                    },
                    ensure_ascii=False,
                ),
            )

        cnt = per_tool_counts.get(tool_name, 0)
        if cnt >= self.max_calls_per_tool:
            middleware_logger.warning(
                f"LoopGuard blocked excessive calls: {tool_name} ({cnt})"
            )
            return ToolMessage(
                tool_call_id=call_id,
                name=tool_name,
                content=json.dumps(
                    {
                        "success": False,
                        "loop_blocked": True,
                        "error": f"工具 {tool_name} 本轮调用次数已达上限（{self.max_calls_per_tool}次），请停止继续调用并汇总已有结果。",
                    },
                    ensure_ascii=False,
                ),
            )

        return None

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        blocked = self._check_before_call(request)
        if blocked is not None:
            return blocked
        return handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        blocked = self._check_before_call(request)
        if blocked is not None:
            return blocked
        return await handler(request)
