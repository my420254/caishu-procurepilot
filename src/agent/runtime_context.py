"""每个流式 Agent 请求的轻量运行时上下文。

LangChain 工具实例在 Agent 构建时创建，不能把特定用户的 Store 或用户 ID
闭包进全局工具对象；ContextVar 让同一个工具在并发请求中仍能读取自己的上下文。
"""
from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any


_current_user_id: ContextVar[str] = ContextVar(
    "erp_agent_current_user_id", default="default_user"
)
_current_store: ContextVar[Any | None] = ContextVar(
    "erp_agent_current_store", default=None
)


def bind_runtime(user_id: str, store: Any | None) -> tuple[Token[str], Token[Any | None]]:
    """把当前请求的用户 ID 和 Store 绑定到当前协程上下文。

    安全边界：配合 `reset_runtime` 在请求的 `try...finally` 块中成对使用，
    保证共享同一套全局工具实例的并发请求不会把 A 用户的数据写进 B 用户的 Store。
    """
    return _current_user_id.set(user_id), _current_store.set(store)


def reset_runtime(tokens: tuple[Token[str], Token[Any | None]]) -> None:
    """用 `bind_runtime` 返回的 Token 恢复上层上下文，防止协程复用导致身份泄漏。"""
    user_token, store_token = tokens
    _current_user_id.reset(user_token)
    _current_store.reset(store_token)


def get_current_user_id() -> str:
    """获取当前协程绑定的用户 ID（未绑定时回退为 `default_user`）。"""
    return _current_user_id.get()


def get_current_store() -> Any | None:
    """获取当前协程绑定的 LangGraph Store 实例（未绑定时返回 `None`）。"""
    return _current_store.get()
