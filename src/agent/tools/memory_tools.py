"""记忆工具：COLD 层按需检索与长期记忆写入（同时支持同步调用与异步线程池非阻塞执行）。"""
from __future__ import annotations

import asyncio

from langchain_core.tools import StructuredTool

from ..memory.config import DEFAULT_MEMORY_CONFIG
from ..memory.keeper import MemoryKeeper
from ..memory.types import EPISODIC, PROCEDURAL, SEMANTIC
from ..runtime_context import get_current_store, get_current_user_id


def _read_memory_sync(query: str, limit: int = 5) -> str:
    store = get_current_store()
    if store is None:
        return "当前没有可用的持久化 Store，无法检索历史记忆。"

    user_id = get_current_user_id()
    try:
        keeper = MemoryKeeper(store, user_id, DEFAULT_MEMORY_CONFIG)
        text = keeper.search_text(query, k=max(1, min(int(limit or 5), 20)))
        return (
            f"{text}\n\n"
            "【核对提示】请严格核对上述记忆中的具体实体名称、型号编码或项目代号是否与用户问题一致；"
            "若核心实体不匹配（或未命中），请如实告知用户没有相关记录，严禁张冠李戴或编造。"
        )
    except Exception as exc:
        return f"检索历史记忆失败: {exc}"


async def _read_memory_async(query: str, limit: int = 5) -> str:
    return await asyncio.to_thread(_read_memory_sync, query, limit)


def _remember_sync(content: str, key: str = "", memory_type: str = "semantic") -> str:
    store = get_current_store()
    if store is None:
        return "当前没有可用的持久化 Store，无法写入记忆。"

    normalized = (memory_type or "semantic").strip().lower()
    if normalized not in (SEMANTIC, PROCEDURAL, EPISODIC):
        return f"不支持的记忆类型: {memory_type}（可选 semantic / procedural）"
    if normalized == EPISODIC:
        return "情节记忆由系统在会话结束时自动归档，不能手动写入；请改用 semantic 或 procedural。"

    user_id = get_current_user_id()
    content = (content or "").strip()
    if not content:
        return "记忆内容不能为空。"

    try:
        keeper = MemoryKeeper(store, user_id, DEFAULT_MEMORY_CONFIG)
        if normalized == PROCEDURAL:
            item = keeper.upsert_procedural(key=key or content[:40], content=content, confidence=0.9)
        else:
            item = keeper.upsert_semantic(
                key=key or content[:40],
                content=content,
                confidence=0.9,
                evidence="用户显式要求记住",
            )
        if item is None:
            return "记忆写入失败。"
        return f"已记住（{normalized}）：{content}"
    except Exception as exc:
        return f"写入记忆失败: {exc}"


async def _remember_async(content: str, key: str = "", memory_type: str = "semantic") -> str:
    return await asyncio.to_thread(_remember_sync, content, key, memory_type)


read_memory = StructuredTool.from_function(
    func=_read_memory_sync,
    coroutine=_read_memory_async,
    name="read_memory",
    description=(
        "检索与当前问题相关的跨会话历史记忆（用户提及“上次/之前/以前合作过”或询问历史分析结论时先调用）。"
        "参数: query (检索意图), limit (默认 5)。"
    ),
)

remember = StructuredTool.from_function(
    func=_remember_sync,
    coroutine=_remember_async,
    name="remember",
    description=(
        "将需要长期保留的员工偏好或作业经验写入跨会话记忆（用户明确要求“记住/以后默认”时调用）。"
        "参数: content (记忆正文), key (可选稳定键如 preferred_chart_type), memory_type (semantic 或 procedural)。"
    ),
)
