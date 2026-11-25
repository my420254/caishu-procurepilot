"""兼容层：存储已统一收敛至 PostgreSQL，保留别名避免外部脚本导入失败。"""
from .postgres_store import PostgresKVStore, _make_item, _to_datetime

MongoDBStore = PostgresKVStore

__all__ = ["PostgresKVStore", "MongoDBStore", "_make_item", "_to_datetime"]
