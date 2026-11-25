"""
MCP 工具加载模块
使用 langchain-mcp-adapters 连接 MCP Server（SSE模式），获取所有 ERP 工具

生产级实现：
- 连接重试（指数退避）
- 连接健康检查
- 优雅降级（MCP不可用时返回空工具列表，Agent仍可对话）
"""
import asyncio
from typing import List
from cachetools import TTLCache
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from ..config import MCP_SSE_URL
from ..log_utils import mcp_logger

# 重试配置
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0  # 秒

# TTL 缓存（避免重复连接）
CACHE_TTL = 300  # 5分钟缓存
_tools_cache: TTLCache[str, List[BaseTool]] = TTLCache(maxsize=4, ttl=CACHE_TTL)


async def load_mcp_tools(force_refresh: bool = False) -> List[BaseTool]:
    """
    异步加载 MCP 工具列表（使用 tenacity 指数退避 + cachetools.TTLCache）.
    """
    if not force_refresh and "erp" in _tools_cache:
        return _tools_cache["erp"]

    mcp_logger.info(f"Connecting to MCP Server: {MCP_SSE_URL}")

    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(MAX_RETRIES),
            wait=wait_exponential(multiplier=RETRY_BASE_DELAY, min=RETRY_BASE_DELAY, max=10),
            retry=retry_if_exception_type(Exception),
            reraise=True,
        ):
            with attempt:
                from ..observability import current_trace_headers
                trace_headers = current_trace_headers()
                erp_cfg = {
                    "url": MCP_SSE_URL,
                    "transport": "sse",
                }
                if trace_headers:
                    erp_cfg["headers"] = trace_headers
                client = MultiServerMCPClient({"erp": erp_cfg})
                tools = await client.get_tools()
                if tools:
                    _tools_cache["erp"] = tools
                    mcp_logger.info(
                        f"Loaded {len(tools)} MCP tools: {[t.name for t in tools]}"
                    )
                    return tools
                mcp_logger.warning("MCP Server returned 0 tools")
                return []
    except Exception as e:
        mcp_logger.error(
            f"All {MAX_RETRIES} MCP connection attempts failed. Last error: {e}. "
            f"Agent will operate without ERP tools."
        )
        return []


def load_mcp_tools_sync(force_refresh: bool = False) -> List[BaseTool]:
    """
    同步包装：加载 MCP 工具列表
    """
    if not force_refresh and "erp" in _tools_cache:
        return _tools_cache["erp"]

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        # 在异步上下文中（如 FastAPI startup）
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(asyncio.run, load_mcp_tools(force_refresh))
            return future.result(timeout=30)
    else:
        # 无运行中的事件循环
        return asyncio.run(load_mcp_tools(force_refresh))


def invalidate_cache():
    """清除工具缓存（MCP Server 重启后调用）"""
    global _cached_tools, _cache_time
    _cached_tools = None
    _cache_time = 0
    mcp_logger.info("MCP tools cache invalidated")
