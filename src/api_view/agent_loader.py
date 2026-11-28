"""
AgentLoader 单例
持有用户级 Agent 实例、PostgreSQL Checkpointer/Store、会话与展示消息持久化
"""
import asyncio
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from psycopg.types.json import Jsonb

from ..agent.env_utils import get_env_int
from ..agent.log_utils import web_logger
from ..agent.schema import ProcurementContext
from .web_config import ensure_agent_tables, get_async_pg_pool, get_pg_pool


@dataclass
class AgentSession:
    """一个用户独享的 Agent、稳定沙箱 Proxy 与串行运行锁。"""

    user_id: str
    username: str
    agent: Any
    run_lock: asyncio.Lock


class AgentLoader:
    """Agent 加载器单例 - 管理 Agent 生命周期与 PG 持久化."""

    _instance: Optional['AgentLoader'] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self.agent = None
        self._checkpointer = None
        self._store = None
        self._sync_pool = None
        self._async_pool = None
        self._sessions: OrderedDict[str, AgentSession] = OrderedDict()
        self.max_sessions: int = max(1, get_env_int("MAX_AGENT_SESSIONS", 64))
        self.evicted_count: int = 0
        self._resources_lock: asyncio.Lock | None = None
        self._sessions_lock: asyncio.Lock | None = None
        self._session_build_locks: dict[str, asyncio.Lock] = {}
        web_logger.info("AgentLoader initialized")

    async def _ensure_resources(self):
        """初始化所有用户共享的 PostgreSQL Store / AsyncPostgresSaver。"""
        if self._store is not None and self._checkpointer is not None:
            return

        if self._resources_lock is None:
            self._resources_lock = asyncio.Lock()

        async with self._resources_lock:
            if self._store is not None and self._checkpointer is not None:
                return
            web_logger.info("Initializing shared PostgreSQL Agent resources...")
            try:
                from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
                from .postgres_store import PostgresKVStore

                sync_pool = await asyncio.to_thread(get_pg_pool)
                await asyncio.to_thread(ensure_agent_tables, sync_pool)
                async_pool = await get_async_pg_pool()

                checkpointer = AsyncPostgresSaver(async_pool)
                await checkpointer.setup()

                self._sync_pool = sync_pool
                self._async_pool = async_pool
                self._checkpointer = checkpointer
                self._store = PostgresKVStore(pool=sync_pool, ensure_schema=False)
                from ..agent.ops_flags import ops_flags_manager
                ops_flags_manager.bind_store(self._store)
                web_logger.info("Shared PostgreSQL Agent resources initialized")
            except Exception as e:
                web_logger.error(f"Failed to initialize shared PostgreSQL Agent resources: {e}")
                raise

    async def initialize(self, user_id: str | None = None, username: str = "用户", role: str = "buyer"):
        """初始化共享 PG 资源，可选地预创建一个用户会话。"""
        await self._ensure_resources()
        if user_id is not None:
            await self.get_session(user_id, username, role=role)

    async def get_session(
        self,
        user_id: str,
        username: str = "用户",
        role: str = "buyer",
        variant: str = "control_v1",
    ) -> AgentSession:
        """获取用户独享的 (user_id, role, variant) Agent 会话，实现 RBAC 与多版本 A/B 物理隔离。"""
        await self._ensure_resources()
        role = role or "buyer"
        variant = (variant or "control_v1").strip() or "control_v1"
        if variant == "control_v1":
            session_key = user_id if role == "buyer" else f"{user_id}:{role}"
        else:
            session_key = f"{user_id}:{role}:{variant}"

        if self._sessions_lock is None:
            self._sessions_lock = asyncio.Lock()
        async with self._sessions_lock:
            existing = self._sessions.get(session_key)
            if existing is not None:
                self._sessions.move_to_end(session_key)
                return existing
            build_lock = self._session_build_locks.setdefault(session_key, asyncio.Lock())

        async with build_lock:
            async with self._sessions_lock:
                existing = self._sessions.get(session_key)
                if existing is not None:
                    self._sessions.move_to_end(session_key)
                    return existing

            if variant == "control_v1":
                if role == "buyer":
                    agent = await asyncio.to_thread(
                        self._build_agent_for_user, user_id, username
                    )
                else:
                    agent = await asyncio.to_thread(
                        self._build_agent_for_user, user_id, username, role
                    )
            else:
                agent = await asyncio.to_thread(
                    self._build_agent_for_user, user_id, username, role, variant
                )
            session = AgentSession(
                user_id=user_id,
                username=username,
                agent=agent,
                run_lock=asyncio.Lock(),
            )
            async with self._sessions_lock:
                max_cap = max(1, int(self.max_sessions))
                while len(self._sessions) >= max_cap:
                    evict_key = next(
                        (k for k, s in self._sessions.items() if not s.run_lock.locked()),
                        None,
                    )
                    if evict_key is None:
                        break
                    self._sessions.pop(evict_key, None)
                    self.evicted_count += 1
                    web_logger.info(f"Evicted idle agent session via LRU: {evict_key}")
                self._sessions[session_key] = session
                self._sessions.move_to_end(session_key)
                self._session_build_locks.pop(session_key, None)
                if user_id == "default_user":
                    self.agent = agent
            web_logger.info(f"Agent session ready for user: {session_key}")
            return session

    def _build_agent_for_user(
        self,
        user_id: str,
        username: str,
        role: str = "buyer",
        variant: str = "control_v1",
    ):
        """在线程池中构建 Agent；其中包含 Docker/PostgreSQL 同步 I/O。"""
        from ..agent.main_agent import create_main_agent

        context = ProcurementContext(user_id=user_id, username=username, role=role)
        return create_main_agent(
            user_context=context,
            checkpointer=self._checkpointer,
            store=self._store,
            variant=variant,
        )

    @property
    def store(self):
        """供请求级工具上下文读取的共享 Store。"""
        return self._store

    def create_config(self, thread_id: str, user_id: str = "default_user") -> dict:
        """创建 LangGraph 运行配置"""
        return {
            "configurable": {
                "thread_id": thread_id,
                "user_id": user_id,
            }
        }

    def generate_thread_id(self) -> str:
        """生成新的会话线程ID"""
        return str(uuid.uuid4())

    def _get_ready_sync_pool(self):
        if self._sync_pool is None:
            pool = get_pg_pool()
            ensure_agent_tables(pool)
            self._sync_pool = pool
        return self._sync_pool

    async def save_display_messages(self, thread_id: str, messages: list):
        """保存前端展示消息到 PostgreSQL"""
        def _op():
            pool = self._get_ready_sync_pool()
            with pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO agent_display_messages (thread_id, messages, updated_at)
                    VALUES (%s, %s, NOW())
                    ON CONFLICT (thread_id) DO UPDATE
                    SET messages = EXCLUDED.messages, updated_at = NOW()
                    """,
                    (thread_id, Jsonb(messages or [])),
                )

        await asyncio.to_thread(_op)

    async def get_display_messages(self, thread_id: str) -> list:
        """获取前端展示消息"""
        def _op() -> list:
            pool = self._get_ready_sync_pool()
            with pool.connection() as conn:
                row = conn.execute(
                    "SELECT messages FROM agent_display_messages WHERE thread_id = %s",
                    (thread_id,),
                ).fetchone()
            return list(row[0]) if row and row[0] else []

        return await asyncio.to_thread(_op)

    async def save_conversation(self, thread_id: str, user_id: str, title: str = "新对话"):
        """保存/更新会话记录（保留已有非默认标题，防止续聊或 /resume 覆盖首轮标题）"""
        def _op():
            pool = self._get_ready_sync_pool()
            with pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO agent_conversations (thread_id, user_id, title, created_at, updated_at)
                    VALUES (%s, %s, %s, NOW(), NOW())
                    ON CONFLICT (thread_id) DO UPDATE
                    SET user_id = EXCLUDED.user_id,
                        title = CASE
                            WHEN COALESCE(agent_conversations.title, '') IN ('', '新对话')
                             AND COALESCE(EXCLUDED.title, '') NOT IN ('', '新对话')
                            THEN EXCLUDED.title
                            ELSE agent_conversations.title
                        END,
                        updated_at = NOW()
                    """,
                    (thread_id, user_id, title),
                )

        await asyncio.to_thread(_op)

    async def get_conversations(self, user_id: str) -> list:
        """获取用户的会话列表"""
        def _op() -> list:
            pool = self._get_ready_sync_pool()
            with pool.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT thread_id, user_id, title, created_at, updated_at
                    FROM agent_conversations
                    WHERE user_id = %s
                    ORDER BY updated_at DESC
                    """,
                    (user_id,),
                ).fetchall()
            out = []
            for tid, uid, title, created_at, updated_at in rows:
                out.append(
                    {
                        "thread_id": tid,
                        "user_id": uid,
                        "title": title,
                        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else str(created_at),
                        "updated_at": updated_at.isoformat() if isinstance(updated_at, datetime) else str(updated_at),
                    }
                )
            return out

        return await asyncio.to_thread(_op)

    async def get_conversation_user_id(self, thread_id: str) -> str | None:
        """查询会话归属，供 resume/state 选择正确的用户 Agent。"""
        def _op() -> str | None:
            pool = self._get_ready_sync_pool()
            with pool.connection() as conn:
                row = conn.execute(
                    "SELECT user_id FROM agent_conversations WHERE thread_id = %s",
                    (thread_id,),
                ).fetchone()
            return str(row[0]) if row else None

        return await asyncio.to_thread(_op)

    async def delete_conversation(self, thread_id: str):
        """删除会话及其关联展示消息和 trace"""
        def _op():
            pool = self._get_ready_sync_pool()
            with pool.connection() as conn:
                conn.execute("DELETE FROM agent_conversations WHERE thread_id = %s", (thread_id,))
                conn.execute("DELETE FROM agent_display_messages WHERE thread_id = %s", (thread_id,))
                conn.execute("DELETE FROM agent_harness_traces WHERE thread_id = %s", (thread_id,))
                conn.execute("DELETE FROM agent_turn_telemetry WHERE thread_id = %s", (thread_id,))

        await asyncio.to_thread(_op)

    async def save_harness_trace(self, thread_id: str, trace: list):
        """保存 Harness 阶段流转 trace 到 PostgreSQL（可观测/审计）。"""
        def _op():
            pool = self._get_ready_sync_pool()
            with pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO agent_harness_traces (thread_id, trace, updated_at)
                    VALUES (%s, %s, NOW())
                    ON CONFLICT (thread_id) DO UPDATE
                    SET trace = EXCLUDED.trace, updated_at = NOW()
                    """,
                    (thread_id, Jsonb(trace or [])),
                )

        await asyncio.to_thread(_op)


agent_loader = AgentLoader()
