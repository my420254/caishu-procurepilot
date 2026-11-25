"""PostgreSQL JSONB 持久化 Store（替代 MongoDBStore，统一收敛至 PG）。"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any, Optional, Sequence

from langgraph.store.base import (
    BaseStore,
    GetOp,
    Item,
    ListNamespacesOp,
    Op,
    PutOp,
    SearchOp,
)
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ..agent.log_utils import web_logger
from .web_config import ensure_agent_tables, get_pg_pool


def _to_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    return datetime.now()


def _make_item(
    namespace: tuple[str, ...],
    key: str,
    value: Any,
    created_at: Any = None,
    updated_at: Any = None,
) -> Item:
    kwargs = {
        "namespace": tuple(namespace),
        "key": key,
        "value": value,
    }
    try:
        return Item(
            created_at=_to_datetime(created_at),
            updated_at=_to_datetime(updated_at),
            **kwargs,
        )
    except TypeError:
        return Item(**kwargs)


class PostgresKVStore(BaseStore):
    """基于 PostgreSQL `agent_kv_store` (TEXT[] + JSONB) 的持久化 BaseStore。"""

    def __init__(
        self,
        pool: ConnectionPool | None = None,
        *,
        dsn: str | None = None,
        ensure_schema: bool = True,
    ) -> None:
        super().__init__()
        if pool is not None:
            self._pool = pool
            self._owns_pool = False
        elif dsn is not None:
            self._pool = ConnectionPool(
                conninfo=dsn,
                min_size=1,
                max_size=10,
                open=True,
                kwargs={"autocommit": True, "prepare_threshold": 0},
            )
            self._owns_pool = True
        else:
            self._pool = get_pg_pool()
            self._owns_pool = False

        if ensure_schema:
            ensure_agent_tables(self._pool)
        web_logger.info("PostgresKVStore initialized (agent_kv_store)")

    @staticmethod
    def _serialize_value(value: Any) -> Any:
        if isinstance(value, (str, int, float, bool, type(None))):
            return value
        if isinstance(value, dict):
            return value
        if isinstance(value, (list, tuple)):
            return list(value)
        return str(value)

    @staticmethod
    def _namespace_prefix_clause(prefix: tuple[str, ...]) -> tuple[str, list[Any]]:
        """构造 PostgreSQL 1-indexed 数组前缀精确匹配条件，防止 alice 串到 alice2。"""
        clean = [str(part) for part in (prefix or ())]
        if not clean:
            return "TRUE", []
        return "namespace[1:%s] = %s::text[]", [len(clean), clean]

    def get(self, namespace: tuple[str, ...], key: str) -> Optional[Item]:
        ns_list = [str(part) for part in namespace]
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                SELECT namespace, key, value, created_at, updated_at
                FROM agent_kv_store
                WHERE namespace = %s::text[] AND key = %s
                """,
                (ns_list, str(key)),
            ).fetchone()
        if not row:
            return None
        return _make_item(tuple(row[0]), row[1], row[2], row[3], row[4])

    def put(self, namespace: tuple[str, ...], key: str, value: Any) -> Item:
        ns_list = [str(part) for part in namespace]
        serialized = self._serialize_value(value)
        with self._pool.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO agent_kv_store (namespace, key, value, created_at, updated_at)
                VALUES (%s::text[], %s, %s, NOW(), NOW())
                ON CONFLICT (namespace, key) DO UPDATE
                SET value = EXCLUDED.value, updated_at = NOW()
                RETURNING created_at, updated_at
                """,
                (ns_list, str(key), Jsonb(serialized)),
            ).fetchone()
        created_at, updated_at = row if row else (datetime.now(), datetime.now())
        return _make_item(tuple(ns_list), str(key), serialized, created_at, updated_at)

    def search(
        self,
        namespace_prefix: tuple[str, ...],
        *,
        query: Optional[str] = None,
        filter: Optional[dict[str, Any]] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Item]:
        del query
        clause, params = self._namespace_prefix_clause(namespace_prefix)
        sql = f"""
            SELECT namespace, key, value, created_at, updated_at
            FROM agent_kv_store
            WHERE {clause}
        """
        if filter:
            sql += " AND value @> %s::jsonb"
            params.append(json.dumps(filter, ensure_ascii=False))
        sql += " ORDER BY updated_at DESC LIMIT %s OFFSET %s"
        params.extend([int(limit), int(offset)])

        with self._pool.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_make_item(tuple(r[0]), r[1], r[2], r[3], r[4]) for r in rows]

    def delete(self, namespace: tuple[str, ...], key: str) -> None:
        ns_list = [str(part) for part in namespace]
        with self._pool.connection() as conn:
            conn.execute(
                "DELETE FROM agent_kv_store WHERE namespace = %s::text[] AND key = %s",
                (ns_list, str(key)),
            )

    def list_namespaces(
        self,
        *,
        prefix: Optional[tuple[str, ...]] = None,
        max_depth: Optional[int] = None,
    ) -> list[tuple[str, ...]]:
        clause, params = self._namespace_prefix_clause(prefix or ())
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT namespace FROM agent_kv_store WHERE {clause}",
                params,
            ).fetchall()
        namespaces: set[tuple[str, ...]] = set()
        for row in rows:
            ns = tuple(row[0] or ())
            if max_depth is not None:
                ns = ns[:max_depth]
            namespaces.add(ns)
        return sorted(namespaces)

    async def aget(self, namespace: tuple[str, ...], key: str) -> Optional[Item]:
        return await asyncio.to_thread(self.get, namespace, key)

    async def aput(self, namespace: tuple[str, ...], key: str, value: Any) -> Item:
        return await asyncio.to_thread(self.put, namespace, key, value)

    async def asearch(
        self,
        namespace_prefix: tuple[str, ...],
        *,
        query: Optional[str] = None,
        filter: Optional[dict[str, Any]] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Item]:
        return await asyncio.to_thread(
            self.search,
            namespace_prefix,
            query=query,
            filter=filter,
            limit=limit,
            offset=offset,
        )

    async def adelete(self, namespace: tuple[str, ...], key: str) -> None:
        await asyncio.to_thread(self.delete, namespace, key)

    async def alist_namespaces(
        self,
        *,
        prefix: Optional[tuple[str, ...]] = None,
        max_depth: Optional[int] = None,
    ) -> list[tuple[str, ...]]:
        return await asyncio.to_thread(
            self.list_namespaces, prefix=prefix, max_depth=max_depth
        )

    def batch(self, ops: Sequence[Op]) -> list[Any]:
        results: list[Any] = []
        for op in ops:
            if isinstance(op, GetOp):
                results.append(self.get(op.namespace, op.key))
            elif isinstance(op, PutOp):
                if op.value is None:
                    self.delete(op.namespace, op.key)
                    results.append(None)
                else:
                    results.append(self.put(op.namespace, op.key, op.value))
            elif isinstance(op, SearchOp):
                results.append(
                    self.search(
                        op.namespace_prefix,
                        query=op.query,
                        filter=op.filter,
                        limit=op.limit,
                        offset=op.offset,
                    )
                )
            elif isinstance(op, ListNamespacesOp):
                prefix = None
                if op.match_conditions:
                    for cond in op.match_conditions:
                        if cond.match_type == "prefix":
                            prefix = tuple(cond.path)
                            break
                results.append(self.list_namespaces(prefix=prefix, max_depth=op.max_depth))
            elif isinstance(op, tuple):
                kind = op[0]
                if kind == "get":
                    results.append(self.get(op[1], op[2]))
                elif kind == "put":
                    results.append(self.put(op[1], op[2], op[3]))
                elif kind == "search":
                    results.append(self.search(op[1], **(op[2] if len(op) > 2 else {})))
                elif kind == "delete":
                    self.delete(op[1], op[2])
                    results.append(None)
                else:
                    results.append(None)
            else:
                results.append(None)
        return results

    async def abatch(self, ops: Sequence[Op]) -> list[Any]:
        return await asyncio.to_thread(self.batch, ops)

    def close(self) -> None:
        if self._owns_pool and self._pool is not None:
            self._pool.close()
            self._owns_pool = False
