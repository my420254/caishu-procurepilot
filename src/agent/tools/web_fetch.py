"""公网网页受控抓取工具（逐跳防 SSRF + 同步/异步双通道）。"""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from langchain_core.tools import StructuredTool

from ..log_utils import agent_logger

DEFAULT_USER_AGENT = "CaiShu-Procurement/1.0"


def _strip_html(html: str) -> str:
    """将 HTML 清洗为紧凑纯文本（剔除 script/style/noscript）。"""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()


def validate_public_http_url(url: str) -> str | None:
    """校验外部 URL 是否为合法公网 HTTP(S) 地址，拦截内网、回环与保留 IP（防 SSRF）。"""
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        return "错误: URL 必须以 http:// 或 https:// 开头"
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        return "安全拦截: URL 缺少有效主机名"
    if hostname in {"localhost", "localhost.localdomain", "metadata.google.internal"} or hostname.endswith(
        (".local", ".internal", ".localhost")
    ):
        return f"安全拦截: 禁止访问内网或本地主机 ({hostname})"

    def _is_non_public_ip(ip_obj) -> bool:
        return (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        )

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_non_public_ip(ip_literal):
            return f"安全拦截: 禁止访问内网、回环或保留 IP ({hostname})"
        return None

    try:
        addr_info = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        return f"安全拦截: 无法解析目标主机 ({hostname}): {exc}"

    ips = []
    for item in addr_info:
        sockaddr = item[4] if len(item) >= 5 else ()
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        ips.append(ip_obj)
        if _is_non_public_ip(ip_obj):
            return f"安全拦截: 目标域名 ({hostname}) 解析到内网或保留地址 ({ip_str})"

    if not ips:
        return f"安全拦截: 目标域名 ({hostname}) 未解析出有效公网 IP"
    return None


def _safe_http_get(
    url: str,
    *,
    timeout: int = 20,
    user_agent: str = DEFAULT_USER_AGENT,
    max_redirects: int = 5,
) -> httpx.Response:
    """同步逐跳防 SSRF HTTP GET。"""
    current_url = str(url or "").strip()
    for _ in range(max_redirects + 1):
        err = validate_public_http_url(current_url)
        if err:
            raise ValueError(err)
        response = httpx.get(
            current_url,
            follow_redirects=False,
            timeout=timeout,
            headers={"User-Agent": user_agent},
        )
        if 300 <= response.status_code < 400:
            location = response.headers.get("location") or response.headers.get("Location")
            if not location:
                return response
            current_url = urljoin(current_url, location)
            continue
        return response
    raise ValueError(f"安全拦截: 重定向次数超过上限 ({max_redirects})")


async def _async_safe_http_get(
    url: str,
    *,
    timeout: int = 20,
    user_agent: str = DEFAULT_USER_AGENT,
    max_redirects: int = 5,
) -> httpx.Response:
    """异步逐跳防 SSRF HTTP GET（不阻塞事件循环）。"""
    import asyncio

    current_url = str(url or "").strip()
    async with httpx.AsyncClient(follow_redirects=False, timeout=timeout, headers={"User-Agent": user_agent}) as client:
        for _ in range(max_redirects + 1):
            err = await asyncio.to_thread(validate_public_http_url, current_url)
            if err:
                raise ValueError(err)
            response = await client.get(current_url)
            if 300 <= response.status_code < 400:
                location = response.headers.get("location") or response.headers.get("Location")
                if not location:
                    return response
                current_url = urljoin(current_url, location)
                continue
            return response
    raise ValueError(f"安全拦截: 重定向次数超过上限 ({max_redirects})")


def _format_fetched_response(url: str, response: httpx.Response, max_chars: int) -> str:
    if response.status_code != 200:
        return f"请求失败: HTTP {response.status_code}"
    content_type = response.headers.get("content-type", "")
    text = _strip_html(response.text) if "text/html" in content_type else response.text
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n\n... [内容已截断，共 {len(response.text)} 字符]"
    agent_logger.info(f"web_fetch: {url} ({len(text)} chars)")
    return text


def _web_fetch_sync(url: str, max_chars: int = 8000) -> str:
    try:
        resp = _safe_http_get(url, timeout=20)
        return _format_fetched_response(url, resp, max_chars)
    except httpx.TimeoutException:
        return f"请求超时: {url}"
    except Exception as exc:
        agent_logger.error(f"web_fetch error: {exc}")
        return f"获取失败: {exc}"


async def _web_fetch_async(url: str, max_chars: int = 8000) -> str:
    try:
        resp = await _async_safe_http_get(url, timeout=20)
        return _format_fetched_response(url, resp, max_chars)
    except httpx.TimeoutException:
        return f"请求超时: {url}"
    except Exception as exc:
        agent_logger.error(f"web_fetch error: {exc}")
        return f"获取失败: {exc}"


web_fetch = StructuredTool.from_function(
    func=_web_fetch_sync,
    coroutine=_web_fetch_async,
    name="web_fetch",
    description=(
        "获取指定公网 HTTP/HTTPS 页面正文（自动清洗 HTML 标签并执行逐跳防 SSRF 校验）。"
        "参数: url (必填完整地址), max_chars (默认 8000)。"
    ),
)
