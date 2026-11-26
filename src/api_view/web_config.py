"""PostgreSQL 连接池与 Agent 状态表统一初始化模块。

架构意图：
1. 统一收敛：所有 Agent 运行状态（对话历史、展示消息、KV 存储、沙箱映射、Harness 轨迹）
   均持久化至同一个 PostgreSQL 实例，与 Go ERP 业务库解耦在独立状态表中，避免多套存储运维负担。
2. 双连接池隔离：同步 ``ConnectionPool`` 供普通业务表读写和 ``PostgresKVStore`` 使用；
   异步 ``AsyncConnectionPool`` 专供 LangGraph ``AsyncPostgresSaver`` 挂载检查点，避免阻塞事件循环。
"""
from __future__ import annotations

import asyncio

from psycopg_pool import AsyncConnectionPool, ConnectionPool

from ..agent.env_utils import get_env

# 环境变量读取优先级：POSTGRES_DSN > ERP_DSN > 本地默认连接串（供开发与集成测试兜底）
DEFAULT_POSTGRES_DSN = "postgresql://postgres:123456@127.0.0.1:15432/erp"
POSTGRES_DSN = get_env("POSTGRES_DSN", get_env("ERP_DSN", DEFAULT_POSTGRES_DSN))

# 进程级单例连接池，通过 FastAPI lifespan shutdown 统一回收
_sync_pool: ConnectionPool | None = None
_async_pool: AsyncConnectionPool | None = None
_async_pool_loop: asyncio.AbstractEventLoop | None = None

# Agent 运行态所需 PostgreSQL 表与索引（全部使用 IF NOT EXISTS 保证可重复幂等执行）
_AGENT_DDL_STATEMENTS: tuple[str, ...] = (
    # 1) 通用 KV 存储表：支撑 LangGraph BaseStore，以 TEXT[] 命名空间实现用户级与业务域级隔离
    """
    CREATE TABLE IF NOT EXISTS agent_kv_store (
        namespace TEXT[] NOT NULL,
        key TEXT NOT NULL,
        value JSONB NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        PRIMARY KEY (namespace, key)
    )
    """,
    # 按更新时间倒序检索（用于 search 接口分页排序）
    """
    CREATE INDEX IF NOT EXISTS idx_agent_kv_store_updated_at
        ON agent_kv_store (updated_at DESC)
    """,
    # 2) 会话元数据表：记录 thread_id 归属用户与标题，用于鉴权归属校验（assert_thread_access）与历史列表
    """
    CREATE TABLE IF NOT EXISTS agent_conversations (
        thread_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '新对话',
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    # 按用户维度查询会话列表时按最近活跃时间倒序返回
    """
    CREATE INDEX IF NOT EXISTS idx_agent_conversations_user_updated
        ON agent_conversations (user_id, updated_at DESC)
    """,
    # 3) 前端展示消息表：保存流式累积后的 UI 视图消息（含工具调用摘要），与 LangGraph 底层 checkpoint 分离
    """
    CREATE TABLE IF NOT EXISTS agent_display_messages (
        thread_id TEXT PRIMARY KEY,
        messages JSONB NOT NULL DEFAULT '[]'::jsonb,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    # 4) Harness 阶段轨迹表：落盘阶段流转与评审器判定事件，便于链路审计与故障回溯
    """
    CREATE TABLE IF NOT EXISTS agent_harness_traces (
        thread_id TEXT PRIMARY KEY,
        trace JSONB NOT NULL DEFAULT '[]'::jsonb,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    # 5) 用户沙箱容器映射表：持久化 user_id -> Docker 容器名，服务重启后可重新接管原沙箱与工作区文件
    """
    CREATE TABLE IF NOT EXISTS agent_sandbox_cache (
        user_id TEXT PRIMARY KEY,
        container_name TEXT NOT NULL,
        payload JSONB NOT NULL DEFAULT '{}'::jsonb,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
)


def get_postgres_dsn() -> str:
    """动态读取 PostgreSQL 连接字符串。

    每次调用都实时读取环境变量，确保单元测试或集成测试通过环境变量覆盖 DSN 时
    无需重启进程即可生效。

    Returns:
        最终生效的 PostgreSQL DSN 连接串。
    """
    return get_env("POSTGRES_DSN", get_env("ERP_DSN", POSTGRES_DSN))


def get_pg_pool() -> ConnectionPool:
    """获取进程级同步 PostgreSQL 连接池（懒加载单例）。

    供建表 DDL、``PostgresKVStore``、会话元数据与沙箱映射持久化使用。

    参数与连接配置说明：
    - ``min_size=2, max_size=20``：预留最小常驻连接，并限制并发峰值连接数防打爆数据库；
    - ``autocommit=True``：单条 SQL 自动提交，避免空转长事务阻塞真空清理或锁表；
    - ``prepare_threshold=0``：禁用 psycopg 自动服务端预处理语句，兼容 PgBouncer 等连接池并规避状态冲突。
    """
    global _sync_pool
    if _sync_pool is None:
        _sync_pool = ConnectionPool(
            conninfo=get_postgres_dsn(),
            min_size=2,
            max_size=20,
            open=True,
            kwargs={"autocommit": True, "prepare_threshold": 0},
        )
    return _sync_pool


async def get_async_pg_pool() -> AsyncConnectionPool:
    """获取进程级异步 PostgreSQL 连接池（专供 LangGraph ``AsyncPostgresSaver`` 使用）。

    psycopg 异步池在构造函数中设 ``open=False``，再显式 ``await pool.open()``
    以契合 asyncio 事件循环生命周期；同样开启 ``autocommit=True`` 与
    ``prepare_threshold=0``，满足 LangGraph checkpoint 建表与并发写入要求。
    """
    global _async_pool, _async_pool_loop
    current_loop = asyncio.get_running_loop()
    if _async_pool is not None and (
        _async_pool_loop is not current_loop or getattr(_async_pool, "closed", False)
    ):
        _async_pool = None
        _async_pool_loop = None

    if _async_pool is None:
        pool = AsyncConnectionPool(
            conninfo=get_postgres_dsn(),
            min_size=2,
            max_size=20,
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": 0},
        )
        await pool.open()
        _async_pool = pool
        _async_pool_loop = current_loop
    return _async_pool


def ensure_agent_tables(pool: ConnectionPool | None = None) -> None:
    """幂等创建 Agent 持久化所需的全部 PostgreSQL 业务表与索引。

    Args:
        pool: 可选外部传入的同步连接池；为 ``None`` 时自动回退到全局 ``get_pg_pool()``。
    """
    target_pool = pool or get_pg_pool()
    with target_pool.connection() as conn:
        for stmt in _AGENT_DDL_STATEMENTS:
            conn.execute(stmt)


async def close_pg_pool() -> None:
    """关闭所有已初始化的 PostgreSQL 异步与同步连接池。

    通常在 FastAPI ``lifespan`` 退出阶段调用，确保连接优雅释放且全局引用复位为 ``None``。
    """
    global _sync_pool, _async_pool, _async_pool_loop
    if _async_pool is not None:
        current_loop = asyncio.get_running_loop()
        if _async_pool_loop is current_loop:
            await _async_pool.close()
        _async_pool = None
        _async_pool_loop = None
    if _sync_pool is not None:
        _sync_pool.close()
        _sync_pool = None
