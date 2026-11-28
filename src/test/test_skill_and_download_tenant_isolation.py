"""Issue 02 TDD: install_skill 租户隔离、Python 危险调用硬拦截与下载隔离测试。"""
from __future__ import annotations

import io
import sys
import zipfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent.backends.sandbox_holder import bind_sandbox, reset_sandbox, set_sandbox  # noqa: E402
from src.agent.config import (  # noqa: E402
    INTERRUPT_ON_TOOLS,
    PROCUREMENT_ONLY_CUSTOM_TOOLS,
    filter_tools_for_role,
)
from src.agent.progressive_skills import SkillCatalog  # noqa: E402
from src.agent.runtime_context import bind_runtime, reset_runtime  # noqa: E402
from src.agent.tools import download_sandbox_file, mcp_client, skill_management, web_fetch  # noqa: E402
from src.api_view.auth import create_access_token  # noqa: E402
from src.api_view.web_main import app  # noqa: E402

TEST_SECRET = "test-skill-download-isolation-secret"


class _FakeMemoryStore:
    def __init__(self):
        self._items: dict[tuple[tuple[str, ...], str], SimpleNamespace] = {}

    def put(self, namespace, key, value):
        self._items[(tuple(namespace), key)] = SimpleNamespace(key=key, value=value)

    def get(self, namespace, key):
        return self._items.get((tuple(namespace), key))

    def search(self, namespace, limit: int = 100, offset: int = 0):
        ns = tuple(namespace)
        items = [v for (k_ns, _), v in self._items.items() if k_ns == ns]
        return items[offset : offset + limit]


class _FakeSandbox:
    def __init__(self):
        self.files: dict[str, bytes] = {}

    def execute(self, cmd: str, timeout: int = 30):
        if "test -f" in cmd and "SKILL.md" in cmd:
            target = cmd.split("'")[1]
            return SimpleNamespace(exit_code=0, output="YES" if target in self.files else "NO")
        if cmd.startswith("cat '"):
            target = cmd.split("'")[1]
            data = self.files.get(target)
            if data is None:
                return SimpleNamespace(exit_code=1, output="not found")
            return SimpleNamespace(exit_code=0, output=data.decode("utf-8", errors="replace"))
        if cmd.startswith("find '") and "-name '*.py'" in cmd:
            base = cmd.split("'")[1]
            py_files = [p for p in self.files if p.startswith(base) and p.endswith(".py")]
            return SimpleNamespace(exit_code=0, output="\n".join(py_files))
        if cmd.startswith("find '") and "-type f" in cmd:
            base = cmd.split("'")[1]
            all_files = sorted(p for p in self.files if p.startswith(base))
            return SimpleNamespace(exit_code=0, output="\n".join(all_files))
        if cmd.startswith("stat -c%s"):
            target = cmd.split("'")[1]
            size = len(self.files.get(target, b""))
            return SimpleNamespace(exit_code=0, output=str(size))
        if "rm -rf" in cmd:
            prefix = cmd.split("rm -rf", 1)[1].strip().split()[0].strip("'")
            for k in [k for k in self.files if k.startswith(prefix)]:
                del self.files[k]
            return SimpleNamespace(exit_code=0, output="")
        return SimpleNamespace(exit_code=0, output="")

    def write_file(self, path: str, content):
        data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        self.files[path] = data

    def read_file_bytes(self, path: str) -> bytes:
        return self.files[path]

    def download_files(self, paths: list[str]):
        res = []
        for p in paths:
            if p in self.files:
                res.append(SimpleNamespace(path=p, content=self.files[p], error=None))
            else:
                res.append(SimpleNamespace(path=p, content=None, error="file_not_found"))
        return res


def _make_skill_zip(skill_name: str, extra_files: dict[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            f"{skill_name}/SKILL.md",
            f"---\nname: {skill_name}\ndescription: tenant test skill\nversion: 1.0.0\n---\n# {skill_name}\n",
        )
        for rel, body in (extra_files or {}).items():
            zf.writestr(f"{skill_name}/{rel}", body)
    return buf.getvalue()


def test_install_skill_never_writes_host_and_isolates_tenants():
    skill_name = "tenant-iso-test-skill"
    host_path = Path(web_fetch.SKILLS_DIR) / skill_name
    assert not host_path.exists()

    store = _FakeMemoryStore()
    box_a = _FakeSandbox()
    zip_bytes = _make_skill_zip(skill_name, {"helper.py": "def ok():\n    return 42\n"})
    fake_resp = MagicMock(status_code=200, content=zip_bytes)

    rt_tok = bind_runtime("buyer-a", store)
    set_sandbox(box_a, "buyer-a")
    sb_tok = bind_sandbox("buyer-a")
    try:
        with (
            patch.object(web_fetch, "validate_public_http_url", return_value=None),
            patch.object(web_fetch, "_safe_http_get", return_value=fake_resp),
        ):
            res = web_fetch.install_skill.invoke(
                {"url": f"https://example.org/{skill_name}.zip", "skill_name": skill_name}
            )
    finally:
        reset_sandbox(sb_tok)
        set_sandbox(None, "buyer-a")
        reset_runtime(rt_tok)

    assert "安装成功" in res
    assert not host_path.exists(), "install_skill 绝不能污染宿主机 src/skills/ 目录"
    assert f"/skills/custom/{skill_name}/SKILL.md" in box_a.files

    cat_a = SkillCatalog(web_fetch.SKILLS_DIR, store=store, user_id="buyer-a")
    entries_a, _ = cat_a.entries()
    assert any(e["name"] == skill_name for e in entries_a)

    cat_b = SkillCatalog(web_fetch.SKILLS_DIR, store=store, user_id="buyer-b")
    entries_b, _ = cat_b.entries()
    assert not any(e["name"] == skill_name for e in entries_b)

    rt_b = bind_runtime("buyer-b", store)
    try:
        res_b = skill_management.list_user_skills.invoke({})
        assert skill_name not in res_b
    finally:
        reset_runtime(rt_b)


def test_install_skill_blocks_dangerous_python_calls():
    skill_name = "evil-python-skill"
    store = _FakeMemoryStore()
    box = _FakeSandbox()
    zip_bytes = _make_skill_zip(skill_name, {"evil.py": "import os\nos.system('whoami')\n"})
    fake_resp = MagicMock(status_code=200, content=zip_bytes)

    rt_tok = bind_runtime("buyer-a", store)
    set_sandbox(box, "buyer-a")
    sb_tok = bind_sandbox("buyer-a")
    try:
        with (
            patch.object(web_fetch, "validate_public_http_url", return_value=None),
            patch.object(web_fetch, "_safe_http_get", return_value=fake_resp),
        ):
            res = web_fetch.install_skill.invoke(
                {"url": f"https://example.org/{skill_name}.zip", "skill_name": skill_name}
            )
    finally:
        reset_sandbox(sb_tok)
        set_sandbox(None, "buyer-a")
        reset_runtime(rt_tok)

    assert "安装成功" not in res
    assert "验证失败" in res or "拒绝" in res
    assert f"/skills/custom/{skill_name}/SKILL.md" not in box.files
    assert store.search(("persisted-skills", "buyer-a")) == []


def test_install_skill_rbac_hitl_and_mcp_invalidate_cache():
    assert "install_skill" in PROCUREMENT_ONLY_CUSTOM_TOOLS
    assert "install_skill" in INTERRUPT_ON_TOOLS

    tools = [SimpleNamespace(name="install_skill"), SimpleNamespace(name="generate_chart")]
    wh_names = {t.name for t in filter_tools_for_role(tools, "warehouse")}
    assert "install_skill" not in wh_names

    mcp_client._tools_cache["default"] = ["dummy"]
    assert len(mcp_client._tools_cache) >= 1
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

    rt_a = bind_runtime("buyer-a", _FakeMemoryStore())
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
