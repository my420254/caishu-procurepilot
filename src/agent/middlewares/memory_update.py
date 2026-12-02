"""用户偏好自动提取与持久化中间件（WARM 层写入口，支持异步非阻塞 aafter_agent）。"""
from __future__ import annotations

import asyncio
from typing import Any

from langchain.agents.middleware import AgentMiddleware, Runtime

from ..log_utils import middleware_logger
from ..memory.config import DEFAULT_MEMORY_CONFIG, MemoryConfig
from ..memory.extractor import CHART_KEYWORDS, OUTPUT_KEYWORDS, extract_preferences
from ..memory.keeper import MemoryKeeper
from ..memory.run_config import current_thread_id


class MemoryUpdateMiddleware(AgentMiddleware):
    CHART_KEYWORDS = CHART_KEYWORDS
    OUTPUT_KEYWORDS = OUTPUT_KEYWORDS

    def __init__(self, store=None, user_id: str = "default_user", config: MemoryConfig | None = None):
        self._store = store
        self._user_id = user_id or "default_user"
        self._config = config or DEFAULT_MEMORY_CONFIG
        self.tools = []

    @property
    def name(self) -> str:
        return "MemoryUpdateMiddleware"

    def after_agent(self, state: Any, runtime: Runtime) -> dict[str, Any] | None:
        if self._store is None:
            return None
        try:
            keeper = MemoryKeeper(self._store, self._user_id, self._config)
            messages = state.get("messages", []) if isinstance(state, dict) else []
            if not messages:
                return None

            start = next(
                (i for i in range(len(messages) - 1, -1, -1) if getattr(messages[i], "type", "") == "human"),
                len(messages),
            )
            current_messages = messages[start:]
            updates = extract_preferences(current_messages, self._config)
            if self._config.llm_extraction_enabled and current_messages:
                from ..config import get_llm
                from ..memory.extractor import llm_extract_preferences

                try:
                    updates.update(llm_extract_preferences(current_messages, get_llm(thinking=False)))
                except Exception as exc:
                    middleware_logger.warning(f"LLM memory extraction failed; using rules: {exc}")
            if not updates:
                return None

            keeper.merge_preferences(updates, source={"thread_id": self._thread_id(runtime)})
            middleware_logger.info(f"User preferences merged: {sorted(updates)}")
        except Exception as exc:
            middleware_logger.warning(f"Failed to update user preferences: {exc}")
        return None

    async def aafter_agent(self, state: Any, runtime: Runtime) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.after_agent, state, runtime)

    @staticmethod
    def _thread_id(runtime: Runtime) -> str:
        return current_thread_id(runtime)
