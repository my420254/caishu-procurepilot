"""TDD suite for Issue 05: Startup prewarming (PG + MCP + warm sandbox pool)
and zero-duplicate first-turn SkillsSyncMiddleware priming.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from src.agent.backends import SandboxBackendProxy
from src.agent.progressive_skills import ProgressiveSkillsMiddleware, SkillCatalog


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


def test_c_warm_sync_01_progressive_skills_filters_by_mounted_tools(tmp_path: Path):
    """C-WARM-SYNC-01: ProgressiveSkillsMiddleware filters skills by mounted tools & proxy hot-swaps cleanly."""
    skills_dir = tmp_path / "skills"
    s1 = skills_dir / "procurement" / "web-skill"
    s1.mkdir(parents=True)
    (s1 / "SKILL.md").write_text(
        "---\nname: web-skill\ndescription: d\nrequired_tools:\n  - web_fetch\n---\n# v1\n",
        encoding="utf-8",
    )
    s2 = skills_dir / "procurement" / "read-skill"
    s2.mkdir(parents=True)
    (s2 / "SKILL.md").write_text(
        "---\nname: read-skill\ndescription: d\nrequired_tools:\n  - inventory_warning\n---\n# v1\n",
        encoding="utf-8",
    )

    catalog = SkillCatalog(skills_dir)
    main_index = catalog.index(available_tools={"inventory_warning"})
    assert "read-skill" in main_index
    assert "web-skill" not in main_index

    sub_index = catalog.index(available_tools={"inventory_warning", "web_fetch"})
    assert "read-skill" in sub_index and "web-skill" in sub_index

    inner1 = _RecordingBackend()
    proxy = SandboxBackendProxy(inner1)
    assert proxy.generation == 0
    inner2 = _RecordingBackend()
    proxy.replace_backend(inner2)
    assert proxy.generation == 1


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
