"""
MCP 工具加载与原生转接层（Streamable HTTP + ToolCallInterceptor）。

职责：
1. 使用官方单端点 `Streamable HTTP`（`/mcp`）连接 `ERP-Procurement-MCP`；
2. 连接失败执行指数退避重试，全部耗尽后严格 Fail-Closed 抛出异常（绝不静默返回空工具列表）；
3. 通过 `langchain-mcp-adapters` 原生 `tool_interceptors` 在每次 `tools/call` 时：
   - 从服务端验签上下文隐式注入 `X-User-Id`、`X-Idempotency-Key`、`X-Trace-Id` 与 `MCP_INTERNAL_TOKEN`；
   - 执行超长结果体积保护（超出阈值时保留结构化头部摘要与总条数提示，防止大分页撑爆上下文）；
   - 将底层网络/超时异常封装为语义化中文 JSON 错误回执。
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Awaitable, Callable, List

from cachetools import TTLCache
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.interceptors import MCPToolCallRequest, MCPToolCallResult
from langchain_mcp_adapters.sessions import StreamableHttpConnection
from mcp.types import CallToolResult, TextContent
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from ..config import MCP_HTTP_URL
from ..log_utils import mcp_logger
from ..runtime_context import get_current_tool_call_id, get_current_user_id

MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0
CACHE_TTL = 300
MAX_MCP_TOOL_OUTPUT_CHARS = 12000

_tools_cache: TTLCache[str, List[BaseTool]] = TTLCache(maxsize=4, ttl=CACHE_TTL)


def _build_outbound_mcp_headers(*, runtime: Any = None) -> dict[str, str]:
    """构造注入 MCP Streamable HTTP 请求的可信内部鉴权头、操作人头、幂等键与链路追踪头。"""
    headers: dict[str, str] = {}

    token = str(os.getenv("MCP_INTERNAL_TOKEN", "") or "").strip()
    if token:
        headers["Authorization"] = token if token.lower().startswith("bearer ") else f"Bearer {token}"

    try:
        from ..observability import current_trace_headers
        trace_hdrs = current_trace_headers()
        if isinstance(trace_hdrs, dict):
            for k, v in trace_hdrs.items():
                if v:
                    headers[k] = str(v)
    except Exception as exc:
        mcp_logger.debug("Trace header extraction skipped: %s", exc)

    user_id = str(get_current_user_id() or "").strip()
    if user_id:
        headers["X-User-Id"] = user_id

    call_id = str(
        get_current_tool_call_id() or getattr(runtime, "tool_call_id", "") or ""
    ).strip()
    if call_id:
        headers["X-Idempotency-Key"] = call_id

    return headers


def truncate_oversized_mcp_output(raw_text: str, *, max_chars: int = MAX_MCP_TOOL_OUTPUT_CHARS) -> str:
    """对超过体积上限的 MCP 返回结果做结构化摘要瘦身，避免单次大分页撑爆模型上下文。"""
    if len(raw_text) <= max_chars:
        return raw_text

    original_chars = len(raw_text)
    try:
        payload = json.loads(raw_text)
    except Exception:
        keep = max(256, max_chars - 240)
        return json.dumps(
            {
                "truncated": True,
                "original_chars": original_chars,
                "notice": f"返回结果超过 {max_chars} 字符上限已自动截断，请缩小分页 size 或增加过滤条件精准查询。",
                "preview": raw_text[:keep],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("records"), list):
            records = data["records"]
            total_records = int(data.get("total") or len(records))
            preview_records: list[Any] = []
            for item in records:
                candidate = {
                    "code": payload.get("code", 200),
                    "message": payload.get("message", "success"),
                    "truncated": True,
                    "original_chars": original_chars,
                    "total_records": total_records,
                    "notice": (
                        f"共 {total_records} 条记录（原始 {original_chars} 字符），已截取前 "
                        f"{len(preview_records) + 1} 条摘要；请指定编码/名称/页码缩小范围。"
                    ),
                    "data": {**data, "records": [*preview_records, item]},
                }
                encoded = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))
                if len(encoded) > max_chars:
                    break
                preview_records.append(item)
            final_obj = {
                "code": payload.get("code", 200),
                "message": payload.get("message", "success"),
                "truncated": True,
                "original_chars": original_chars,
                "total_records": total_records,
                "notice": (
                    f"共 {total_records} 条记录（原始 {original_chars} 字符），已截取前 "
                    f"{len(preview_records)} 条摘要；请指定编码/名称/页码缩小范围。"
                ),
                "data": {**data, "records": preview_records},
            }
            return json.dumps(final_obj, ensure_ascii=False, separators=(",", ":"))

        if isinstance(data, list):
            total_records = len(data)
            preview_items: list[Any] = []
            for item in data:
                candidate = {
                    "code": payload.get("code", 200),
                    "message": payload.get("message", "success"),
                    "truncated": True,
                    "original_chars": original_chars,
                    "total_records": total_records,
                    "notice": (
                        f"共 {total_records} 条记录（原始 {original_chars} 字符），已截取前 "
                        f"{len(preview_items) + 1} 条摘要；请缩小检索范围。"
                    ),
                    "data": [*preview_items, item],
                }
                encoded = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))
                if len(encoded) > max_chars:
                    break
                preview_items.append(item)
            final_obj = {
                "code": payload.get("code", 200),
                "message": payload.get("message", "success"),
                "truncated": True,
                "original_chars": original_chars,
                "total_records": total_records,
                "notice": (
                    f"共 {total_records} 条记录（原始 {original_chars} 字符），已截取前 "
                    f"{len(preview_items)} 条摘要；请缩小检索范围。"
                ),
                "data": preview_items,
            }
            return json.dumps(final_obj, ensure_ascii=False, separators=(",", ":"))

    keep = max(256, max_chars - 260)
    return json.dumps(
        {
            "truncated": True,
            "original_chars": original_chars,
            "notice": f"返回结果超过 {max_chars} 字符上限已自动截断，请增加过滤条件缩小查询范围。",
            "preview": raw_text[:keep],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


async def erp_tool_call_interceptor(
    request: MCPToolCallRequest,
    handler: Callable[[MCPToolCallRequest], Awaitable[MCPToolCallResult]],
) -> MCPToolCallResult:
    """MCP 客户端原生拦截器：注入身份/幂等/鉴权 Header，执行结果体积保护与语义化错误转换。"""
    merged_headers = {
        **(request.headers or {}),
        **_build_outbound_mcp_headers(runtime=request.runtime),
    }
    updated_request = request.override(headers=merged_headers)

    try:
        result = await handler(updated_request)
    except Exception as exc:
        mcp_logger.error("MCP tool call %s failed: %s", request.name, exc)
        err_json = json.dumps(
            {
                "code": 503,
                "message": f"采购网关工具 {request.name} 调用暂时不可用（{type(exc).__name__}: {exc}），请稍后重试或告知用户网关异常。",
                "data": None,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return CallToolResult(content=[TextContent(type="text", text=err_json)], isError=True)

    if isinstance(result, CallToolResult) and result.content:
        new_content = []
        changed = False
        for item in result.content:
            if isinstance(item, TextContent) and len(item.text) > MAX_MCP_TOOL_OUTPUT_CHARS:
                new_content.append(
                    TextContent(type="text", text=truncate_oversized_mcp_output(item.text))
                )
                changed = True
            else:
                new_content.append(item)
        if changed:
            return CallToolResult(
                content=new_content,
                structuredContent=result.structuredContent,
                isError=result.isError,
            )

    return result


async def load_mcp_tools(force_refresh: bool = False) -> List[BaseTool]:
    """异步通过单端点 Streamable HTTP 加载全部 MCP 工具列表（失败严格 Fail-Closed）。"""
    if not force_refresh and "erp" in _tools_cache:
        return _tools_cache["erp"]

    mcp_logger.info(f"Connecting to MCP Server (Streamable HTTP): {MCP_HTTP_URL}")

    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(MAX_RETRIES),
            wait=wait_exponential(multiplier=RETRY_BASE_DELAY, min=RETRY_BASE_DELAY, max=10),
            retry=retry_if_exception_type(Exception),
            reraise=True,
        ):
            with attempt:
                init_headers = _build_outbound_mcp_headers()
                erp_conn = StreamableHttpConnection(
                    transport="streamable_http",
                    url=MCP_HTTP_URL,
                    **({"headers": init_headers} if init_headers else {}),
                )
                client = MultiServerMCPClient(
                    {"erp": erp_conn},
                    tool_interceptors=[erp_tool_call_interceptor],
                )
                tools = await client.get_tools()
                if tools:
                    _tools_cache["erp"] = tools
                    mcp_logger.info(
                        f"Loaded {len(tools)} MCP tools via Streamable HTTP: {[t.name for t in tools]}"
                    )
                    return tools
                raise RuntimeError(f"MCP Server at {MCP_HTTP_URL} returned 0 tools")
    except Exception as e:
        mcp_logger.error(f"All {MAX_RETRIES} MCP connection attempts failed. Last error: {e}")
        raise RuntimeError(
            f"MCP Server unavailable at {MCP_HTTP_URL} after {MAX_RETRIES} attempts (Fail-Closed): {e}"
        ) from e


def load_mcp_tools_sync(force_refresh: bool = False) -> List[BaseTool]:
    """同步包装：加载 MCP 工具列表。"""
    if not force_refresh and "erp" in _tools_cache:
        return _tools_cache["erp"]

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(asyncio.run, load_mcp_tools(force_refresh))
            return future.result(timeout=30)
    return asyncio.run(load_mcp_tools(force_refresh))


def invalidate_cache():
    """清除工具缓存（MCP Server 重启或令牌切换后调用）。"""
    _tools_cache.clear()
    mcp_logger.info("MCP tools cache invalidated")
