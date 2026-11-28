"""TDD suite for Issue 05: Startup prewarming (PG + MCP + warm sandbox pool)
and zero-duplicate first-turn SkillsSyncMiddleware priming.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from src.agent.backends.sandbox_proxy import SandboxBackendProxy
from src.agent.middlewares.skills_sync import SkillsSyncMiddleware


class _RecordingBackend:
    def __init__(self, generation: int = 1):
        self._generation = generation
        self.writes: list[str] = []
        self.deletes: list[str] = []

    @property
    def generation(self) -> int:
        return self._generation

    def write_file(self, path: str, content) -> str:
        self.writes.append(path)
        return f"OK: {path}"

    def rm(self, path: str) -> None:
        self.deletes.append(path)


def test_c_warm_sync_01_prime_skips_first_turn_and_rebuilds_on_generation_bump(tmp_path: Path):
    """C-WARM-SYNC-01: prime_from_local prevents duplicate upload; generation bump triggers full resync."""
    skills_dir = tmp_path / "skills"
    s1 = skills_dir / "procurement" / "demo-skill"
    s1.mkdir(parents=True)
    skill_file = s1 / "SKILL.md"
    skill_file.write_text("---\nname: demo\ndescription: d\n---\n# v1\n", encoding="utf-8")
    extra_file = s1 / "helper.py"
    extra_file.write_text("print('v1')\n", encoding="utf-8")

    inner1 = _RecordingBackend()
    proxy = SandboxBackendProxy(inner1)
    mw = SkillsSyncMiddleware(skills_dir=skills_dir, sandbox_backend=proxy)

    # Simulate bootstrap_sandbox already uploaded files -> prime middleware
    mw.prime_from_local()
    assert len(inner1.writes) == 0

    # First agent turn must perform 0 uploads
    mw.before_agent({}, None)
    assert len(inner1.writes) == 0

    # Modify 1 file -> incremental sync uploads ONLY that 1 file
    extra_file.write_text("print('v2')\n", encoding="utf-8")
    mw.before_agent({}, None)
    assert len(inner1.writes) == 1
    assert inner1.writes[0].endswith("helper.py")

    # Swap underlying container -> generation bumps -> full resync uploads all 2 files
    inner2 = _RecordingBackend()
    proxy.replace_backend(inner2)
    mw.before_agent({}, None)
    assert len(inner2.writes) == 2


def test_c_prewarm_life_01_prewarm_runtime_and_opt_out(monkeypatch):
    """C-PREWARM-LIFE-01: prewarm_runtime warms PG, MCP tools, and sandbox warm pool; respects opt-out."""
    from src.api_view import web_main

    init_mock = AsyncMock()
    mcp_mock = AsyncMock(return_value=[SimpleNamespace(name="part_get")] * 23)
    warm_mock = MagicMock()

    monkeypatch.setenv("ENABLE_STARTUP_PREWARM", "false")
    with (
        patch.object(web_main.agent_loader, "initialize", init_mock),
        patch("src.agent.tools.mcp_client.load_mcp_tools", mcp_mock),
        patch.object(web_main.sandbox_manager, "ensure_warm_pool", warm_mock),
    ):
        skipped = asyncio.run(web_main.prewarm_runtime())
        assert skipped.get("skipped") is True
        init_mock.assert_not_awaited()
        mcp_mock.assert_not_awaited()
        warm_mock.assert_not_called()

    monkeypatch.setenv("ENABLE_STARTUP_PREWARM", "true")
    with (
        patch.object(web_main.agent_loader, "initialize", init_mock),
        patch("src.agent.tools.mcp_client.load_mcp_tools", mcp_mock),
        patch.object(web_main.sandbox_manager, "ensure_warm_pool", warm_mock),
        patch.object(web_main, "SANDBOX_WARM_POOL_SIZE", 1),
    ):
        res = asyncio.run(web_main.prewarm_runtime())
        assert res["pg_initialized"] is True
        assert res["mcp_tools_cached"] == 23
        assert res["warm_pool_checked"] is True
        init_mock.assert_awaited_once()
        mcp_mock.assert_awaited_once()
        warm_mock.assert_called_once()
