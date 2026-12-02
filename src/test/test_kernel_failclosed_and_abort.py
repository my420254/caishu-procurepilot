"""工单 01 行为测试：死代码与外网装包清退、Fail-Closed 零吞错、SSE 断连即停止损与全链路异步化。"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest


def test_dead_modules_remote_skill_installer_and_legacy_shims_removed():
    """验证高危远程装包链路、JEV 冗余路由与历史兼容死代码已彻底删除，仅保留 8 个专业采购技能。"""
    root = Path(__file__).resolve().parents[2]

    assert importlib.util.find_spec("src.agent.jev_router") is None
    assert importlib.util.find_spec("src.agent.middlewares.user_skills_restore") is None
    assert importlib.util.find_spec("src.agent.tools.skill_management") is None
    assert not (root / "src" / "skills" / "main" / "skill-management").exists()

    from src.agent import main_agent
    from src.agent.memory.keeper import MemoryKeeper
    from src.agent.middlewares import stock_idempotency
    from src.agent.progressive_skills import SkillCatalog
    from src.agent.tools import web_fetch

    assert not hasattr(web_fetch, "install_skill")
    assert not hasattr(main_agent, "precompute_agent_context")
    assert not hasattr(stock_idempotency, "StockIdempotencyMiddleware")
    assert not hasattr(MemoryKeeper, "migrate_legacy_preferences")

    catalog = SkillCatalog(root / "src" / "skills")
    entries = catalog.entries()
    assert len(entries) == 8
    assert all(e["id"].startswith("builtin/procurement/") for e in entries)


@pytest.mark.asyncio
async def test_mcp_client_harness_config_and_chat_state_are_strictly_fail_closed(tmp_path: Path, monkeypatch):
    """验证 mcp_client、load_harness_config、chat_state 与沙箱构建绝不静默吞错或走危险后门。"""
    from fastapi.testclient import TestClient
    from src.agent.backends import sandbox_setup
    from src.agent.harness import load_harness_config
    from src.agent.main_agent import create_main_agent
    from src.agent.tools import mcp_client
    from src.api_view.agent_loader import agent_loader
    from src.api_view.auth import create_access_token, get_auth_secret
    from src.api_view.web_main import app

    # 1. MCP 不可达时必须显式抛异常，绝不能返回 [] 造成缓存 0 工具残废 Agent
    mcp_client.invalidate_cache()
    with patch.object(mcp_client, "MAX_RETRIES", 1), patch(
        "src.agent.tools.mcp_client.MultiServerMCPClient"
    ) as mock_cls:
        mock_inst = mock_cls.return_value
        mock_inst.get_tools = AsyncMock(side_effect=ConnectionError("mcp connection refused"))
        with pytest.raises(RuntimeError, match="MCP"):
            await mcp_client.load_mcp_tools(force_refresh=True)

    # 2. harness_config.yaml 缺失或语法损坏必须显式报错
    with pytest.raises(FileNotFoundError):
        load_harness_config(tmp_path / "missing.yaml")

    broken_yaml = tmp_path / "broken.yaml"
    broken_yaml.write_text("review: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Harness config"):
        load_harness_config(broken_yaml)

    # 3. 即使环境变量设置 ALLOW_UNSAFE_LOCAL_SHELL / ALLOW_UNSAFE_BASIC_SANDBOX，沙箱失败也一律报错阻断
    monkeypatch.setenv("ALLOW_UNSAFE_LOCAL_SHELL", "true")
    monkeypatch.setenv("ALLOW_UNSAFE_BASIC_SANDBOX", "true")
    with patch("src.agent.backends.sandbox_manager.sandbox_manager.get_sandbox", side_effect=RuntimeError("no docker")):
        with pytest.raises(RuntimeError):
            create_main_agent()

    class _FailContainers:
        def get(self, _n):
            raise sandbox_setup.docker.errors.NotFound("missing")

        def run(self, **_kw):
            raise RuntimeError("seccomp failed")

    with patch(
        "src.agent.backends.sandbox_setup.docker.from_env",
        return_value=SimpleNamespace(containers=_FailContainers(), close=lambda: None),
    ):
        with pytest.raises(RuntimeError):
            sandbox_setup.create_secure_sandbox(sandbox_setup.SandboxConfig(name="fail-sbx", runtimes=[]))

    # 4. /api/chat/{thread_id}/state 读取底层图状态失败时返回 503，绝不伪造 interrupted=False
    secret = get_auth_secret() or "test-secret-key-123456"
    tok = create_access_token("u-state", "采购", "buyer", secret)

    async def _broken_get_state(*_a, **_kw):
        raise RuntimeError("postgres checkpointer disconnected")

    fake_session = SimpleNamespace(
        user_id="u-state",
        username="采购",
        agent=SimpleNamespace(aget_state=_broken_get_state),
        run_lock=asyncio.Lock(),
    )
    monkeypatch.setattr(agent_loader, "initialize", AsyncMock())
    monkeypatch.setattr(agent_loader, "get_conversation_user_id", AsyncMock(return_value="u-state"))
    monkeypatch.setattr(agent_loader, "get_session", AsyncMock(return_value=fake_session))

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/api/chat/th-broken-state/state", headers={"Authorization": f"Bearer {tok}"})
    assert resp.status_code == 503


def test_subagent_tool_resolution_forbids_unsafe_substring_matching():
    """验证子代理工具解析仅允许精确匹配或分组前缀匹配，禁止危险的子串模糊匹配。"""
    from langchain_core.tools import StructuredTool
    from src.agent.subagents.loader import resolve_subagent_tools

    tools = [
        StructuredTool.from_function(func=lambda: "ok", name="reorder_malicious_write", description="bad"),
        StructuredTool.from_function(func=lambda: "ok", name="evil_part_destroyer", description="bad2"),
        StructuredTool.from_function(func=lambda: "ok", name="order_get", description="good"),
    ]
    cfg = [
        {
            "name": "test-sub",
            "description": "desc",
            "system_prompt": "sys",
            "tools": ["order", "part"],
        }
    ]
    resolved = resolve_subagent_tools(cfg, tools)
    matched_names = {t.name for t in resolved[0]["tools"]}
    assert matched_names == {"order_get"}
    assert "reorder_malicious_write" not in matched_names
    assert "evil_part_destroyer" not in matched_names


@pytest.mark.asyncio
async def test_sse_client_disconnect_aborts_model_stream_and_records_aborted_telemetry():
    """验证客户端断开网页连接时立即中止下游模型流推理（省算力止损）并记录 status='aborted'。"""
    from src.agent.ops_flags import ops_flags_manager
    from src.api_view.agent_loader import agent_loader
    from src.api_view.api.chat import stream_chat_response

    ops_flags_manager.reset_flags()
    emitted_model_steps = 0
    recorded: list[dict] = []
    disconnected = False

    class _FakeRequest:
        async def is_disconnected(self) -> bool:
            return disconnected

    async def _slow_astream(**_kwargs):
        nonlocal emitted_model_steps, disconnected
        for idx in range(5):
            emitted_model_steps += 1
            if idx == 1:
                disconnected = True
            yield (), "messages", (SimpleNamespace(type="ai", content=f"chunk-{idx} ", tool_call_chunks=None, tool_calls=None), {})
            await asyncio.sleep(0.005)

    fake_session = SimpleNamespace(
        user_id="u-abort",
        username="采购",
        agent=SimpleNamespace(_caishu_variant="control_v1", astream=_slow_astream),
        run_lock=asyncio.Lock(),
    )

    with patch.object(agent_loader, "get_session", AsyncMock(return_value=fake_session)), patch.object(
        agent_loader, "get_display_messages", AsyncMock(return_value=[])
    ), patch.object(agent_loader, "save_display_messages", AsyncMock()), patch.object(
        agent_loader, "save_harness_trace", AsyncMock()
    ), patch("src.agent.telemetry.record_turn_telemetry", side_effect=lambda _p, **kw: recorded.append(kw)):
        out = []
        async for ev in stream_chat_response(
            message="生成长篇分析",
            thread_id="th-abort-1",
            user_id="u-abort",
            username="采购",
            role="buyer",
            http_request=_FakeRequest(),
        ):
            out.append(ev)

    assert emitted_model_steps < 5, f"断连后模型流未及时中止，仍跑完了全部 {emitted_model_steps} 步"
    assert len(recorded) == 1
    assert recorded[0]["status"] == "aborted"


@pytest.mark.asyncio
async def test_async_web_fetch_embeddings_and_memory_middlewares_non_blocking():
    """验证 web_fetch 异步调用、向量 aembed_one 与记忆中间件 aafter_agent 异步接口完备可用。"""
    from langgraph.store.memory import InMemoryStore
    from src.agent.memory.embeddings import OpenAICompatibleEmbeddingProvider
    from src.agent.middlewares.memory_consolidation import MemoryConsolidationMiddleware
    from src.agent.middlewares.memory_update import MemoryUpdateMiddleware
    from src.agent.tools.web_fetch import web_fetch

    # 1. 记忆中间件必须具备原生异步 aafter_agent 钩子
    store = InMemoryStore()
    up_mw = MemoryUpdateMiddleware(store=store, user_id="u-async")
    con_mw = MemoryConsolidationMiddleware(store=store, user_id="u-async")
    state = {"messages": [SimpleNamespace(type="human", content="记住我默认偏好折线图")]}
    rt = SimpleNamespace(config={"configurable": {"thread_id": "th-async-mem"}})
    await up_mw.aafter_agent(state, rt)
    await con_mw.aafter_agent(state, rt)

    # 2. EmbeddingProvider 具备原生异步 aembed_one
    def _mock_embed(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": [0.5, 0.5, 0.5]}]})

    provider = OpenAICompatibleEmbeddingProvider(
        api_base="https://api.example.org/v1",
        api_key="sk-test",
        model_name="bge-m3",
        transport=httpx.MockTransport(_mock_embed),
    )
    vec = await provider.aembed_one("谐波减速机")
    assert vec == [0.5, 0.5, 0.5]

    # 3. web_fetch.ainvoke 原生异步执行
    with patch("src.agent.tools.web_fetch.validate_public_http_url", return_value=None), patch(
        "src.agent.tools.web_fetch._async_safe_http_get",
        AsyncMock(return_value=httpx.Response(200, headers={"content-type": "text/html"}, text="<h1>报价 2680 元</h1>")),
    ):
        txt = await web_fetch.ainvoke({"url": "https://vendor.example.org/price"})
        assert "报价 2680 元" in txt
