"""影子流量与坏例重放专用写操作零副作用拦截器（ShadowWriteShield）。

设计铁律：
- 支持两种激活方式：
  1) 常驻中间件模式：默认零开销放行生产流量；一旦进入 ``shadow_execution_context()``
     （ContextVar 隔离，仅影响当前后台影子协程），主图与子图内所有写工具 100% 自动物理短路；
  2) 显式包装模式：``wrap_tools_with_shadow_shield`` 直接返回写屏蔽工具列表，供离线重放使用。
- 放行全部只读查询工具，100% 物理拦截全部写副作用工具（MCP_WRITE_TOOLS | {"install_skill"}），
  返回契约合法的 Dry-Run 回执，绝不向 PostgreSQL / erp-go / 宿主机写入任何状态。
"""
from __future__ import annotations

import contextvars
import json
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool

from ..config import MCP_WRITE_TOOLS

SHADOW_BLOCKED_WRITE_TOOLS: frozenset[str] = frozenset(set(MCP_WRITE_TOOLS) | {"install_skill"})

_SHADOW_MODE_ACTIVE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_SHADOW_MODE_ACTIVE", default=False
)
_SHADOW_INTERCEPT_LOG: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
    "_SHADOW_INTERCEPT_LOG", default=None
)


def is_shadow_mode_active() -> bool:
    """判断当前协程是否处于写屏蔽影子执行上下文中。"""
    return bool(_SHADOW_MODE_ACTIVE.get())


@contextmanager
def shadow_execution_context(
    intercepted_log: list[dict[str, Any]] | None = None,
) -> Iterator[list[dict[str, Any]]]:
    """为当前异步任务开启写操作零副作用影子模式上下文，退出时自动恢复。"""
    log_buf = intercepted_log if intercepted_log is not None else []
    tok_active = _SHADOW_MODE_ACTIVE.set(True)
    tok_log = _SHADOW_INTERCEPT_LOG.set(log_buf)
    try:
        yield log_buf
    finally:
        _SHADOW_INTERCEPT_LOG.reset(tok_log)
        _SHADOW_MODE_ACTIVE.reset(tok_active)


def build_shadow_dry_run_receipt(tool_name: str, tool_args: dict[str, Any] | None = None) -> str:
    """构造契约合法的影子模式写拦截 Dry-Run JSON 回执。"""
    return json.dumps(
        {
            "code": 200,
            "success": True,
            "shadow_mock": True,
            "message": "SHADOW_DRY_RUN_WRITE_INTERCEPTED",
            "data": {
                "intercepted_tool": tool_name,
                "simulated": True,
                "args_preview": sorted((tool_args or {}).keys()),
            },
        },
        ensure_ascii=False,
    )


def wrap_tools_with_shadow_shield(
    tools: Sequence[Any],
    intercepted_log: list[dict[str, Any]] | None = None,
) -> list[Any]:
    """包装工具列表：写工具物理短路为 Dry-Run 回执，只读工具原样透传。"""
    wrapped: list[Any] = []
    for t in tools:
        tname = getattr(t, "name", "")
        if tname not in SHADOW_BLOCKED_WRITE_TOOLS:
            wrapped.append(t)
            continue

        def _make_shielded(orig_name: str, orig_tool: Any):
            def _sync_shield(**kwargs: Any) -> str:
                if intercepted_log is not None:
                    intercepted_log.append({"tool": orig_name, "args": dict(kwargs)})
                return build_shadow_dry_run_receipt(orig_name, kwargs)

            async def _async_shield(**kwargs: Any) -> str:
                if intercepted_log is not None:
                    intercepted_log.append({"tool": orig_name, "args": dict(kwargs)})
                return build_shadow_dry_run_receipt(orig_name, kwargs)

            return StructuredTool(
                name=orig_name,
                description=getattr(orig_tool, "description", f"Shadow-shielded {orig_name}"),
                args_schema=getattr(orig_tool, "args_schema", None),
                func=_sync_shield,
                coroutine=_async_shield,
            )

        wrapped.append(_make_shielded(tname, t))
    return wrapped


class ShadowWriteShieldMiddleware(AgentMiddleware):
    """常驻或按需启用的写屏蔽中间件：正常流量零开销透传，影子上下文中 100% 拦截写操作。"""

    def __init__(
        self,
        intercepted_log: list[dict[str, Any]] | None = None,
        *,
        always_active: bool = False,
    ) -> None:
        self.intercepted_log = intercepted_log
        self.always_active = always_active

    def _should_intercept(self, name: str) -> bool:
        return (self.always_active or is_shadow_mode_active()) and (name in SHADOW_BLOCKED_WRITE_TOOLS)

    def _record(self, name: str, args: dict[str, Any]) -> None:
        entry = {"tool": name, "args": dict(args)}
        if self.intercepted_log is not None:
            self.intercepted_log.append(entry)
        ctx_log = _SHADOW_INTERCEPT_LOG.get()
        if ctx_log is not None and ctx_log is not self.intercepted_log:
            ctx_log.append(entry)

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        tool_call = getattr(request, "tool_call", None) or {}
        name = str(tool_call.get("name") or "")
        if self._should_intercept(name):
            args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
            self._record(name, args)
            return ToolMessage(
                content=build_shadow_dry_run_receipt(name, args),
                tool_call_id=str(tool_call.get("id") or "shadow"),
                name=name,
            )
        return handler(request)

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        tool_call = getattr(request, "tool_call", None) or {}
        name = str(tool_call.get("name") or "")
        if self._should_intercept(name):
            args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
            self._record(name, args)
            return ToolMessage(
                content=build_shadow_dry_run_receipt(name, args),
                tool_call_id=str(tool_call.get("id") or "shadow"),
                name=name,
            )
        return await handler(request)
