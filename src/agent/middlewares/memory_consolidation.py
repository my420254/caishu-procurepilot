"""情节记忆归档与遗忘扫描中间件（COLD 层维护，支持异步非阻塞 aafter_agent）。"""
from __future__ import annotations

import asyncio
from typing import Any

from langchain.agents.middleware import AgentMiddleware, Runtime

from ..log_utils import middleware_logger
from ..memory.config import DEFAULT_MEMORY_CONFIG, MemoryConfig
from ..memory.keeper import MemoryKeeper
from ..memory.run_config import current_thread_id


class MemoryConsolidationMiddleware(AgentMiddleware):
    def __init__(self, store=None, user_id: str = "default_user", config: MemoryConfig | None = None):
        self._store = store
        self._user_id = user_id or "default_user"
        self._config = config or DEFAULT_MEMORY_CONFIG
        self.tools = []

    @property
    def name(self) -> str:
        return "MemoryConsolidationMiddleware"

    def after_agent(self, state: Any, runtime: Runtime) -> dict[str, Any] | None:
        if self._store is None:
            return None
        try:
            messages = state.get("messages", []) if isinstance(state, dict) else []
            if not messages:
                return None

            thread_id = self._thread_id(runtime)
            keeper = MemoryKeeper(self._store, self._user_id, self._config)
            from ..memory.extractor import summarize_episode

            digest = summarize_episode(messages, self._config, thread_id=thread_id)
            if thread_id and digest and digest.get("summary"):
                keeper.archive_episode(
                    thread_id,
                    goal=digest.get("goal", ""),
                    summary=digest.get("summary", ""),
                    task_type=digest.get("task_type", "general"),
                    tags=digest.get("tags"),
                    tools=digest.get("tools"),
                    source={
                        "thread_id": thread_id,
                        "task_type": digest.get("task_type"),
                        "tools": digest.get("tools", [])[:10],
                    },
                )
            forgotten = keeper.forget()
            if any(forgotten.values()):
                middleware_logger.info(f"Memory sweep: {forgotten}")
        except Exception as exc:
            middleware_logger.warning(f"Failed to consolidate memory: {exc}")
        return None

    async def aafter_agent(self, state: Any, runtime: Runtime) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.after_agent, state, runtime)

    @staticmethod
    def _thread_id(runtime: Runtime) -> str:
        return current_thread_id(runtime)
