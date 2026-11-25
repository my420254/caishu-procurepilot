# 01_api_view：PostgreSQL 统一持久化层与 `PostgresKVStore`

> **文件归属**：[`src/api_view/web_config.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/web_config.py)、[`src/api_view/postgres_store.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/postgres_store.py)、[`src/api_view/mongodb_store.py`](file:///home/yang/ERP-AGENT-open-source/src/api_view/mongodb_store.py)（兼容别名）  
> **模块定位**：P7 存储收敛核心组件。在单一 **PostgreSQL** 数据库上承担双连接池治理、5 张 Agent 自研业务表自动迁移，以及兼容 LangGraph `BaseStore`（含 `TEXT[]` 数组命名空间前缀隔离与 `JSONB` 属性过滤）的统一持久层。

---

## 一、模块职责与为什么放弃“MongoDB + SQLite + PG”三库拼盘？

早期版本为了凑合 LangGraph 组件，让 `Agent` 用 MongoDB 存 KV 和前端消息、本地 SQLite 存 Checkpoint、Go 后端再用 PostgreSQL。结果是运维要维护 3 套数据库、冷启动慢且无法利用统一 ACID 事务。
由于本项目是典型的 **B 端内部采购审批系统**，并发温和但强求账本一致性与低运维成本，我们在 P7 全面收敛到唯一一套 **PostgreSQL**，带来三个直接红利：
1. 业务订单/库存（Go）与 Agent Checkpoint / 长期记忆 / 沙箱生命周期全部在同一台 PG 实例，备份恢复极简；
2. 利用 PG 原生 **`TEXT[]` 数组切片前缀（`namespace[1:N] = $::text[]`）** 做到字符串前缀绝无仅有的物理防串户；
3. 利用 PG **`JSONB` `@>` 包含操作符与 GIN 索引** 直接在 SQL 层完成 KV 记忆元数据筛选，无需将全量记忆拉到 Python 内存遍历。

---

## 二、核心数据结构、表设计与双连接池参数

### 1. `web_config.py` 双连接池设计（同步池 + 异步池）

| 连接池 | 驱动类型 | 参数配置 | 负责服务组件 |
| :--- | :--- | :--- | :--- |
| **`get_pg_pool()`** | `psycopg_pool.ConnectionPool` | `min_size=2, max_size=20`<br/>`autocommit=True, prepare_threshold=0` | `ensure_agent_tables` DDL、`PostgresKVStore`（同步接口 + `asyncio.to_thread` 桥接）、会话/消息/Trace 表读写、沙箱容器映射 |
| **`get_async_pg_pool()`** | `psycopg_pool.AsyncConnectionPool` | `min_size=2, max_size=20, open=False` (异步 `await pool.open()`)<br/>`autocommit=True, prepare_threshold=0` | **LangGraph `AsyncPostgresSaver`** 断点挂起与跨实例状态恢复 |

> **关键细节**：`prepare_threshold=0` 禁止 `psycopg 3` 隐式开启服务端 prepared statement，确保经过 PgBouncer 事务级连接池或高频表结构更新时不抛 `prepared statement does not exist`；`autocommit=True` 契合 `AsyncPostgresSaver.setup()` 与独立单语句查询。

### 2. PostgreSQL 5 张自研 Agent 业务表（外加 LangGraph Checkpointer 自动表）
1. **`agent_kv_store`**：`namespace TEXT[]`, `key TEXT`, `value JSONB`, `created_at`, `updated_at`（主键 `(namespace, key)`，附 GIN 索引加速数组前缀与 JSONB 查询）；
2. **`agent_conversations`**：`thread_id TEXT PK`, `user_id TEXT`, `title TEXT`, `created_at`, `updated_at`（配合 `(user_id, updated_at DESC)` 索引支持会话侧边栏列表与租户归属检验）；
3. **`agent_display_messages`**：`thread_id TEXT PK`, `messages JSONB`（存放脱敏精简后的 UI 聊天气泡流）；
4. **`agent_harness_traces`**：`thread_id TEXT PK`, `trace JSONB`（存放 Harness 四阶段状态流转审计轨迹）；
5. **`agent_sandbox_cache`**：`user_id TEXT PK`, `container_id`, `container_name`, `expires_at`（跨重启接管存活的 Docker 沙箱容器）。

---

## 三、`PostgresKVStore` 前缀隔离与 Checkpoint 流转时序图

```mermaid
sequenceDiagram
    autonumber
    participant Caller as 调用方(StoreBackend / MemoryKeeper / Skills)
    participant KVStore as PostgresKVStore(BaseStore)
    participant SyncPool as Sync ConnectionPool(psycopg 3)
    participant AsyncCkpt as AsyncPostgresSaver(Checkpointer)
    participant AsyncPool as AsyncConnectionPool
    participant PGDB as PostgreSQL(:15432/erp)

    Note over Caller,PGDB: 场景一：KV Store 读取/检索与 TEXT[] 前缀严密隔离
    Caller->>KVStore: search(namespace_prefix=("memories", "alice"), filter={"kind": "pref"})
    KVStore->>KVStore: _namespace_prefix_clause 构造:<br/>namespace[1:2] = ARRAY['memories','alice']::text[]
    KVStore->>SyncPool: 取连接执行 WHERE namespace[1:2]=... AND value @> '{"kind":"pref"}'::jsonb
    SyncPool->>PGDB: 走 GIN / PK 索引精准命中 ("alice" 绝不会误命中 "alice2")
    PGDB-->>KVStore: 返回行数据并组装 LangGraph Item 对象

    Note over AsyncCkpt,PGDB: 场景二：LangGraph 异步断点读写 (为什么不能用同步 PostgresSaver)
    Caller->>AsyncCkpt: astream / Command(resume=...)
    AsyncCkpt->>AsyncPool: await aget_tuple / aput (全异步非阻塞事件循环)
    AsyncPool->>PGDB: 原子持久化或跨实例还原 Graph State 与 __interrupt__ 快照
    PGDB-->>Caller: 返回精准恢复后的图运行节点
```

---

## 四、核心源码拆解与实战踩坑记录

1. **为什么 `_namespace_prefix_clause` 用 `namespace[1:%s] = %s::text[]` 而不是字符串 `LIKE 'prefix%'`？**
   - 早期用拼接路径字符串时，查询前缀 `("memories", "user_1")` 用 `LIKE 'memories/user_1%'` 会把 `"user_10"`、`user_100` 一起查出来造成严重**跨租户越权数据泄露**！
   - PostgreSQL 数组采用 1-based 下标切片：`namespace[1:2] = ARRAY['memories', 'user_1']::text[]`，仅当数组前两元素逐个严格相等时才算命中，零模糊串户可能（见 [`postgres_store.py:99-105`](file:///home/yang/ERP-AGENT-open-source/src/api_view/postgres_store.py#L99-L105)）。
2. **`psycopg 3` 多语句 DDL 坑（`ensure_agent_tables`）**：
   - 在 `psycopg2` 时代常见写法是一个三引号长字符串拼接 5 个 `CREATE TABLE ...; CREATE INDEX ...;` 直接丢进 `conn.execute()`。升级到 `psycopg 3` 驱动时底层协议会直接报 `cannot insert multiple commands into a prepared statement`！
   - 修复见 [`web_config.py:139-148`](file:///home/yang/ERP-AGENT-open-source/src/api_view/web_config.py#L139-L148)：把全部表与索引拆分成独立字符串列表 `_AGENT_DDL_STATEMENTS`，在单次连接中 `for stmt in _AGENT_DDL_STATEMENTS: conn.execute(stmt)`，既保持幂等冷启建表又完全符合 `psycopg 3` 协议规范。
3. **`batch()` 支持 `PutOp(value=None)` 删除兼容**：
   - 当前版本 `langgraph.store.base` 不再单独导出 `DeleteOp`，而是约定通过 `PutOp(namespace, key, value=None)` 表达删除操作（[`postgres_store.py:235-238`](file:///home/yang/ERP-AGENT-open-source/src/api_view/postgres_store.py#L235-L238)），代码明确识别 `op.value is None` 并转调 `self.delete(...)`，与 `MemoryKeeper` 的条目清理及 `abatch()` 异步包装完全对接。
4. **`get_postgres_dsn()` 动态读取而非模块导入期冻结**：
   - 单测或集成环境常在导入模块后再修改 `os.environ["POSTGRES_DSN"]`，因此每次建立连接池前实时读环境变量确保测库与生库完全隔离。

---

## 五、常见陷阱与面试提问点

- **常见陷阱**：千万别把同步 `PostgresSaver` 传给 FastAPI 的 `agent.astream(...)`（LangGraph 异步图执行器会直接抛出 `NotImplementedError: PostgresSaver does not support async methods`）。必须配合 `AsyncConnectionPool` 使用 `AsyncPostgresSaver`。
- **高频面试题**：
  1. `PostgresKVStore` 同时承载同步方法 (`put/get/search`) 和异步方法 (`aput/aget/asearch`) 是怎么适配的？（同步用 `ConnectionPool`，异步方法通过 `asyncio.to_thread(...)` 把同步池调用卸载到工作线程中避免卡死 FastAPI 主事件循环。）
  2. 为什么需要 `mongodb_store.py` 这个兼容文件？（保持历史入口与部分旧测试调用兼容，内部薄包装导向 `PostgresKVStore`，做到零破坏平滑迁移。）
