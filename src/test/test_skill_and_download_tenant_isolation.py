"""下载产物跨租户物理隔离与 MCP 缓存主动失效测试。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent.backends.sandbox_holder import bind_sandbox, reset_sandbox, set_sandbox  # noqa: E402
from src.agent.runtime_context import bind_runtime, reset_runtime  # noqa: E402
from src.agent.tools import download_sandbox_file, mcp_client  # noqa: E402
from src.api_view.auth import create_access_token  # noqa: E402
from src.api_view.web_main import app  # noqa: E402

TEST_SECRET = "test-skill-download-isolation-secret"


class _FakeSandbox:
    def __init__(self):
        self.files: dict[str, bytes] = {}

    def write_file(self, path: str, content):
        data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        self.files[path] = data

    def read_file_bytes(self, path: str) -> bytes:
        return self.files[path]

    def download_files(self, paths: list[str]):
        return [
            SimpleNamespace(path=p, content=self.files.get(p), error=None if p in self.files else "file_not_found")
            for p in paths
        ]


def test_mcp_client_invalidate_cache_clears_cached_tools():
    mcp_client._tools_cache["erp"] = ["dummy"]
    assert len(mcp_client._tools_cache) == 1
    mcp_client.invalidate_cache()
    assert len(mcp_client._tools_cache) == 0


@pytest.mark.asyncio
async def test_download_sandbox_file_and_api_isolate_by_tenant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WEB_AUTH_REQUIRED", "true")
    monkeypatch.setenv("WEB_AUTH_SECRET", TEST_SECRET)
    monkeypatch.setattr(download_sandbox_file, "DOWNLOAD_DIR", tmp_path)
    import src.api_view.web_main as web_main_mod

    monkeypatch.setattr(web_main_mod, "DOWNLOAD_DIR", tmp_path)

    box_a = _FakeSandbox()
    box_a.write_file("/workspace/output/secret_a.txt", b"confidential-a")

    rt_a = bind_runtime("buyer-a", None)
    set_sandbox(box_a, "buyer-a")
    sb_a = bind_sandbox("buyer-a")
    try:
        res = download_sandbox_file.download_sandbox_file.invoke(
            {"remote_path": "/workspace/output/secret_a.txt", "filename": "secret_a.txt"}
        )
    finally:
        reset_sandbox(sb_a)
        set_sandbox(None, "buyer-a")
        reset_runtime(rt_a)

    assert "/api/download/secret_a.txt" in res
    assert (tmp_path / "buyer-a" / "secret_a.txt").read_bytes() == b"confidential-a"

    tok_a = create_access_token("buyer-a", "采购A", "buyer", secret=TEST_SECRET)
    tok_b = create_access_token("buyer-b", "采购B", "buyer", secret=TEST_SECRET)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        r_a = await client.get("/api/download/secret_a.txt", headers={"Authorization": f"Bearer {tok_a}"})
        assert r_a.status_code == 200
        assert r_a.content == b"confidential-a"

        r_b = await client.get("/api/download/secret_a.txt", headers={"Authorization": f"Bearer {tok_b}"})
        assert r_b.status_code == 404
