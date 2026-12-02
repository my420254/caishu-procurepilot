"""
HTTP 基础客户端模块
httpx AsyncClient 单例（连接池、超时），封装 GET/POST/PUT/PATCH/DELETE，
统一处理 Streamable HTTP 请求头透传（X-User-Id / X-Idempotency-Key / X-Trace-Id）、
外部 ERP 鉴权头与紧凑 JSON 序列化。
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional

import httpx
from fastmcp.server.dependencies import get_http_headers

from .server_config import ERP_BASE_URL, HTTP_MAX_CONNECTIONS, HTTP_TIMEOUT

_logger = logging.getLogger("mcp")


def compact_json(result: Any) -> str:
    """统一紧凑 JSON 序列化（去除 indent=2 冗余缩进，降低约 20%~40% 工具回执 Token）。"""
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def current_mcp_request_context() -> tuple[str | None, str | None, dict[str, str]]:
    """从当前 FastMCP Streamable HTTP 请求读取可信 X-User-Id、X-Idempotency-Key 与链路追踪头。"""
    raw = get_http_headers(
        include={"x-user-id", "x-idempotency-key", "x-trace-id", "traceparent"}
    ) or {}
    user_id = str(raw.get("x-user-id") or "").strip() or None
    idem_key = str(raw.get("x-idempotency-key") or "").strip() or None
    trace_hdrs: dict[str, str] = {}
    if raw.get("x-trace-id"):
        trace_hdrs["X-Trace-Id"] = str(raw["x-trace-id"]).strip()
    if raw.get("traceparent"):
        trace_hdrs["traceparent"] = str(raw["traceparent"]).strip()
    return user_id, idem_key, trace_hdrs


class ERPHttpClient:
    """ERP 后端 HTTP 客户端单例。"""

    _instance: Optional["ERPHttpClient"] = None
    _client: Optional[httpx.AsyncClient] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=ERP_BASE_URL,
                timeout=httpx.Timeout(HTTP_TIMEOUT),
                limits=httpx.Limits(
                    max_connections=HTTP_MAX_CONNECTIONS,
                    max_keepalive_connections=10,
                ),
                headers={"Content-Type": "application/json"},
            )
        return self._client

    def _build_headers(
        self,
        *,
        idempotency_key: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, str]:
        """构造出站 HTTP 头：外部 ERP 鉴权头 + 链路 Trace 头 + 写幂等键 + 操作人 ID。"""
        headers: dict[str, str] = {}

        api_token = str(os.getenv("ERP_API_TOKEN", "") or "").strip()
        auth_header = str(os.getenv("ERP_AUTH_HEADER", "") or "").strip()
        if auth_header:
            if ":" in auth_header:
                k, v = auth_header.split(":", 1)
                headers[k.strip()] = v.strip()
            else:
                headers["Authorization"] = auth_header
        elif api_token:
            headers["Authorization"] = (
                api_token if api_token.lower().startswith("bearer ") else f"Bearer {api_token}"
            )

        ctx_user_id, ctx_idem_key, ctx_trace_hdrs = current_mcp_request_context()
        for k, v in ctx_trace_hdrs.items():
            if v:
                headers[k] = v

        if not ctx_trace_hdrs:
            try:
                from ..agent.observability import current_trace_headers
                trace_hdrs = current_trace_headers()
                if isinstance(trace_hdrs, dict):
                    for k, v in trace_hdrs.items():
                        if v:
                            headers[k] = str(v)
            except Exception as exc:
                _logger.debug("Local trace header fallback skipped: %s", exc)

        effective_idem = str(idempotency_key or ctx_idem_key or "").strip()
        effective_user = str(user_id or ctx_user_id or "").strip()
        if effective_idem:
            headers["X-Idempotency-Key"] = effective_idem
        if effective_user:
            headers["X-User-Id"] = effective_user
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        json_data: Optional[dict] = None,
        idempotency_key: str | None = None,
        user_id: str | None = None,
    ) -> dict:
        if params:
            params = {k: v for k, v in params.items() if v is not None}
        headers = self._build_headers(idempotency_key=idempotency_key, user_id=user_id)
        try:
            response = await self.client.request(
                method,
                path,
                params=params,
                json=json_data,
                headers=headers or None,
            )
            return self._handle_response(response)
        except httpx.TimeoutException as exc:
            return {
                "code": 504,
                "message": f"ERP service timeout: {exc}",
                "data": None,
            }
        except httpx.HTTPError as exc:
            return {
                "code": 503,
                "message": f"ERP service unavailable: {exc}",
                "data": None,
            }

    async def get(
        self,
        path: str,
        params: Optional[dict] = None,
        *,
        user_id: str | None = None,
    ) -> dict:
        return await self._request("GET", path, params=params, user_id=user_id)

    async def post(
        self,
        path: str,
        json_data: Optional[dict] = None,
        params: Optional[dict] = None,
        *,
        idempotency_key: str | None = None,
        user_id: str | None = None,
    ) -> dict:
        return await self._request(
            "POST",
            path,
            params=params,
            json_data=json_data,
            idempotency_key=idempotency_key,
            user_id=user_id,
        )

    async def put(
        self,
        path: str,
        json_data: Optional[dict] = None,
        params: Optional[dict] = None,
        *,
        idempotency_key: str | None = None,
        user_id: str | None = None,
    ) -> dict:
        return await self._request(
            "PUT",
            path,
            params=params,
            json_data=json_data,
            idempotency_key=idempotency_key,
            user_id=user_id,
        )

    async def patch(
        self,
        path: str,
        params: Optional[dict] = None,
        *,
        idempotency_key: str | None = None,
        user_id: str | None = None,
    ) -> dict:
        return await self._request(
            "PATCH",
            path,
            params=params,
            idempotency_key=idempotency_key,
            user_id=user_id,
        )

    async def delete(self, path: str, *, user_id: str | None = None) -> dict:
        return await self._request("DELETE", path, user_id=user_id)

    def _handle_response(self, response: httpx.Response) -> dict:
        try:
            data = response.json()
            if response.status_code == 200:
                return data
            return {
                "code": response.status_code,
                "message": f"HTTP Error: {response.status_code}",
                "data": data,
            }
        except json.JSONDecodeError:
            return {
                "code": response.status_code,
                "message": f"Response not JSON: {response.text[:500]}",
                "data": None,
            }

    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()


erp_client = ERPHttpClient()
