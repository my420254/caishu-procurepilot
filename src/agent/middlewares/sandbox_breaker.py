"""
中间件 7: 沙箱熔断器
基于标准库 pybreaker 实现三态熔断（CLOSED / OPEN / HALF-OPEN），
连续 N 次沙箱工具调用失败 → 短路 → 降级响应（避免无限重试拖垮系统）。
"""
from typing import Any, Callable, Awaitable

import pybreaker
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from ..log_utils import middleware_logger


class _BreakerListener(pybreaker.CircuitBreakerListener):
    def state_change(self, cb, old_state, new_state):
        middleware_logger.warning(f"Sandbox circuit breaker {old_state.name} -> {new_state.name}")


class SandboxCircuitBreakerMiddleware(AgentMiddleware):
    """
    沙箱熔断器中间件（基于 pybreaker.CircuitBreaker）.

    仅拦截沙箱相关工具（execute, run_code, 图表/报告工具等），MCP/ERP 工具不受影响。
    """

    SANDBOX_TOOLS = {
        "execute",
        "run_code",
        "run_python",
        "run_script",
        "shell",
        "bash",
        "create_chart",
        "generate_chart",
        "render_chart",
        "export_report",
    }

    def __init__(
        self,
        failure_threshold: int = 3,
        recovery_timeout: float = 60.0,
    ):
        self._failure_threshold = failure_threshold
        self._recovery_timeout = recovery_timeout
        self._breaker = pybreaker.CircuitBreaker(
            fail_max=failure_threshold,
            reset_timeout=recovery_timeout,
            listeners=[_BreakerListener()],
            name="sandbox_circuit_breaker",
        )
        self.tools = []

    @property
    def name(self) -> str:
        return "SandboxCircuitBreakerMiddleware"

    @property
    def state(self) -> str:
        return self._breaker.current_state

    def _is_sandbox_tool(self, tool_name: str) -> bool:
        """判断工具是否依赖沙箱"""
        return tool_name.lower() in self.SANDBOX_TOOLS

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """拦截沙箱工具调用，通过 pybreaker 实现线程安全的熔断与半开探测。"""
        tool_name = request.tool_call.get("name", "")
        if not self._is_sandbox_tool(tool_name):
            return await handler(request)

        try:
            # pybreaker.call_async 需要 tornado；直接驱动 state.before_call / _handle_success / _handle_error 适配 asyncio。
            self._breaker.state.before_call(lambda: None)
            result = await handler(request)
            self._breaker.state._handle_success()
            return result
        except pybreaker.CircuitBreakerError:
            middleware_logger.warning(f"Circuit breaker OPEN: skipping sandbox tool '{tool_name}'")
            return ToolMessage(
                content=(
                    f"[沙箱暂时不可用] 工具 '{tool_name}' 被熔断器拦截。"
                    f"沙箱服务正在恢复中，请稍后重试或使用其他工具完成任务。"
                ),
                tool_call_id=request.tool_call.get("id", ""),
                status="error",
            )
        except Exception as e:
            try:
                self._breaker.state._handle_error(e, reraise=False)
            except pybreaker.CircuitBreakerError:
                pass
            return ToolMessage(
                content=(
                    f"[沙箱调用失败] {tool_name}: {str(e)[:200]}。"
                    f"连续失败 {self._breaker.fail_counter} 次。"
                ),
                tool_call_id=request.tool_call.get("id", ""),
                status="error",
            )
