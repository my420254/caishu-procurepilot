"""Web 服务与持久化层包（api_view）。

负责 FastAPI 应用装配、HS256 JWT 鉴权与 RBAC 职责分离、租户限流、
PostgreSQL 连接池与业务表管理、Agent 会话缓存以及 SSE 流式对话路由。
"""
