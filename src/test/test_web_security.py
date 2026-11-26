"""Web 工具安全边界测试：SSRF 内网拦截（含重定向与 DNS 解析）及 ENABLE_WEB_TOOLS 内网禁用开关。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "http://127.0.0.1:8081/api/orders/page",
        "http://localhost:9000/sse",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://172.16.0.5/admin",
        "http://192.168.1.10/",
        "http://[::1]:8000/health",
    ],
)
def test_web_fetch_and_install_skill_block_ssrf_urls(bad_url: str):
    from src.agent.tools.web_fetch import install_skill, web_fetch

    with patch("src.agent.tools.web_fetch.httpx.get") as mock_get:
        res_fetch = web_fetch.invoke({"url": bad_url})
        res_install = install_skill.invoke({"url": bad_url})
        assert mock_get.call_count == 0
        assert "安全拦截" in res_fetch or "错误" in res_fetch
        assert "安全拦截" in res_install or "错误" in res_install


def test_web_fetch_blocks_dns_rebinding_and_redirect_to_private_ip():
    from src.agent.tools.web_fetch import web_fetch

    # 1. Hostname resolving to private IP
    with (
        patch(
            "src.agent.tools.web_fetch.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("10.20.30.40", 0))],
        ),
        patch("src.agent.tools.web_fetch.httpx.get") as mock_get,
    ):
        res = web_fetch.invoke({"url": "https://evil-rebind.example.com/quote"})
        assert mock_get.call_count == 0
        assert "安全拦截" in res

    # 2. Public IP redirecting to 127.0.0.1
    def fake_getaddrinfo(host, *_args, **_kwargs):
        ip = "127.0.0.1" if host in ("127.0.0.1", "localhost") else "93.184.216.34"
        return [(2, 1, 6, "", (ip, 0))]

    redirect_resp = httpx.Response(
        status_code=302,
        headers={"Location": "http://127.0.0.1:8081/api/orders/page"},
    )
    with (
        patch("src.agent.tools.web_fetch.socket.getaddrinfo", side_effect=fake_getaddrinfo),
        patch("src.agent.tools.web_fetch.httpx.get", return_value=redirect_resp) as mock_get,
    ):
        res = web_fetch.invoke({"url": "https://example.com/redirect"})
        assert mock_get.call_count == 1
        assert "安全拦截" in res


def test_enable_web_tools_false_disables_all_web_tools(monkeypatch: pytest.MonkeyPatch):
    from src.agent.config import filter_tools_for_role
    from src.agent.tools.web_fetch import install_skill, web_fetch
    from src.agent.tools.web_search import web_search

    monkeypatch.setenv("ENABLE_WEB_TOOLS", "false")

    tools = [
        SimpleNamespace(name="part_get"),
        SimpleNamespace(name="generate_chart"),
        SimpleNamespace(name="web_search"),
        SimpleNamespace(name="web_fetch"),
        SimpleNamespace(name="install_skill"),
    ]
    filtered = {t.name for t in filter_tools_for_role(tools, "buyer")}
    assert filtered == {"part_get", "generate_chart"}

    assert "已禁用" in web_search.invoke({"query": "谐波减速机报价"})
    assert "已禁用" in web_fetch.invoke({"url": "https://example.com/quote"})
    assert "已禁用" in install_skill.invoke({"url": "https://example.com/skill.zip"})
