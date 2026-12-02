"""每个流式 Agent 请求的轻量运行时上下文（ContextVar 线程/协程隔离）。"""
from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

_current_user_id: ContextVar[str] = ContextVar(
    "erp_agent_current_user_id", default="default_user"
)
_current_store: ContextVar[Any | None] = ContextVar(
    "erp_agent_current_store", default=None
)
_current_tool_call_id: ContextVar[str] = ContextVar(
    "erp_agent_current_tool_call_id", default=""
)


def bind_runtime(user_id: str, store: Any | None) -> tuple[Token[str], Token[Any | None]]:
    """绑定当前协程经 JWT 验签的用户 ID 与 Store。"""
    return _current_user_id.set(user_id), _current_store.set(store)


def reset_runtime(tokens: tuple[Token[str], Token[Any | None]]) -> None:
    """恢复上层协程上下文，防止并发请求串读身份。"""
    user_token, store_token = tokens
    _current_user_id.reset(user_token)
    _current_store.reset(store_token)


def bind_tool_call_context(tool_call_id: str) -> Token[str]:
    """绑定当前工具调用稳定 ID（供 MCP 转接层自动生成 X-Idempotency-Key）。"""
    return _current_tool_call_id.set(tool_call_id or "")


def reset_tool_call_context(token: Token[str]) -> None:
    """恢复工具调用上下文。"""
    _current_tool_call_id.reset(token)


def get_current_user_id() -> str:
    return _current_user_id.get()


def get_current_store() -> Any | None:
    return _current_store.get()


def get_current_tool_call_id() -> str:
    return _current_tool_call_id.get()
