"""ERP 智能采购助手核心源码根包。

下辖三个顶层子系统：
- ``agent``：基于 LangGraph DeepAgent 的多智能体编排、中间件与托管 Docker 沙箱后端。
- ``api_view``：基于 FastAPI 的 Web 网关、SSE 流式对话接口、JWT 鉴权与 PostgreSQL 持久化层。
- ``mcp_server``：基于 FastMCP 的工具网关，将 Go ERP 后端的供应商、零部件、订单与库存能力暴露给 Agent。
"""
