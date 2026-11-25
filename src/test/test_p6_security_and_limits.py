"""P6 安全加固、RBAC 职责分离、限流并发与沙箱 Fail-Closed 边界测试。"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from collections import OrderedDict
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.api_view.agent_loader import agent_loader
from src.api_view.auth import create_access_token, verify_access_token
from src.api_view.rate_limit import WebRateLimiter, web_rate_limiter
from src.api_view.web_main import DOWNLOAD_DIR, app


TEST_SECRET = "p6-test-signing-secret-2026"


@pytest.fixture(autouse=True)
def _clean_security_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WEB_AUTH_REQUIRED", "true")
    monkeypatch.setenv("WEB_AUTH_SECRET", TEST_SECRET)
    web_rate_limiter.reset(rate_per_sec=100.0, burst=100, max_inflight=32, max_buckets=1000)
    orig_sessions = agent_loader._sessions
    orig_max = agent_loader.max_sessions
    orig_evicted = agent_loader.evicted_count
    orig_store = agent_loader._store
    agent_loader._sessions = OrderedDict()
    agent_loader.evicted_count = 0
    yield
    agent_loader._sessions = orig_sessions
    agent_loader.max_sessions = orig_max
    agent_loader.evicted_count = orig_evicted
    agent_loader._store = orig_store
    web_rate_limiter.reset()


def _make_mock_agent():
    async def astream(**_kwargs):
        yield (), "messages", (SimpleNamespace(type="ai", content="ok"), {})
        yield (), "values", {}

    async def aget_state(_config):
        return SimpleNamespace(next=())

    return SimpleNamespace(astream=astream, aget_state=aget_state)


@pytest.mark.asyncio
async def test_jwt_auth_and_fail_closed(monkeypatch: pytest.MonkeyPatch):
    token = create_access_token("buyer-01", "采购员A", "buyer", secret=TEST_SECRET, ttl_seconds=120)
    ident = verify_access_token(token, secret=TEST_SECRET)
    assert ident.user_id == "buyer-01"
    assert ident.role == "buyer"

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. 缺失 Authorization -> 401
        r_missing = await client.get("/api/auth/me")
        assert r_missing.status_code == 401

        # 2. 篡改签名 -> 401
        head, body, sig = token.split(".")
        bad_sig = ("A" if sig[0] != "A" else "B") + sig[1:]
        r_tampered = await client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {head}.{body}.{bad_sig}"}
        )
        assert r_tampered.status_code == 401

        # 3. 过期令牌 -> 401
        expired = create_access_token("buyer-01", "采购员A", "buyer", secret=TEST_SECRET, ttl_seconds=-10)
        r_exp = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
        assert r_exp.status_code == 401

        # 4. 合法令牌 -> 200
        r_ok = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r_ok.status_code == 200
        assert r_ok.json()["user_id"] == "buyer-01"

        # 5. WEB_AUTH_SECRET 未配置时 Fail-Closed -> 503
        monkeypatch.setenv("WEB_AUTH_SECRET", "")
        r_fail_closed = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r_fail_closed.status_code == 503
        r_readyz = await client.get("/readyz")
        assert r_readyz.status_code == 503


@pytest.mark.asyncio
async def test_stream_ignores_spoofed_user_id_and_blocks_cross_tenant():
    buyer_a = create_access_token("buyer-a", "采购A", "buyer", secret=TEST_SECRET)
    buyer_b = create_access_token("buyer-b", "采购B", "buyer", secret=TEST_SECRET)
    admin = create_access_token("admin-1", "管理员", "admin", secret=TEST_SECRET)

    saved_owners: dict[str, str] = {}

    async def fake_save_conv(thread_id: str, user_id: str, title: str = ""):
        del title
        saved_owners.setdefault(thread_id, user_id)

    async def fake_get_owner(thread_id: str):
        return saved_owners.get(thread_id)

    async def fake_stream_resp(**kwargs):
        yield f"event: done\ndata: {json.dumps({'thread_id': kwargs['thread_id'], 'owner': kwargs['user_id']})}\n\n"

    with ExitStack() as stack:
        stack.enter_context(patch.object(agent_loader, "initialize", AsyncMock()))
        stack.enter_context(patch.object(agent_loader, "save_conversation", AsyncMock(side_effect=fake_save_conv)))
        stack.enter_context(patch.object(agent_loader, "get_conversation_user_id", AsyncMock(side_effect=fake_get_owner)))
        stack.enter_context(patch.object(agent_loader, "get_display_messages", AsyncMock(return_value=[])))
        stack.enter_context(patch.object(agent_loader, "get_conversations", AsyncMock(return_value=[])))
        stack.enter_context(patch.object(agent_loader, "delete_conversation", AsyncMock()))
        stack.enter_context(patch.object(agent_loader, "get_session", AsyncMock(return_value=SimpleNamespace(agent=_make_mock_agent()))))
        stack.enter_context(patch("src.api_view.api.chat.stream_chat_response", side_effect=fake_stream_resp))

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. 请求体故意伪造 evil_user，必须强制按 JWT buyer-a 落库
            res = await client.post(
                "/api/chat/stream",
                headers={"Authorization": f"Bearer {buyer_a}"},
                json={"message": "查库存", "thread_id": "t-a-1", "user_id": "evil_user", "username": "假老板"},
            )
            assert res.status_code == 200
            assert saved_owners["t-a-1"] == "buyer-a"

            # 2. buyer-b 跨用户偷看/删除/查状态/续聊 -> 全部 403
            for method, path in [
                ("GET", "/api/history/t-a-1/messages"),
                ("DELETE", "/api/history/t-a-1"),
                ("GET", "/api/chat/t-a-1/history"),
                ("GET", "/api/chat/t-a-1/state"),
                ("GET", "/api/history?user_id=buyer-a"),
            ]:
                r_cross = await client.request(method, path, headers={"Authorization": f"Bearer {buyer_b}"})
                assert r_cross.status_code == 403, f"{method} {path} returned {r_cross.status_code}"

            # 3. 本人 buyer-a 与管理员 admin 可正常访问
            assert (await client.get("/api/history/t-a-1/messages", headers={"Authorization": f"Bearer {buyer_a}"})).status_code == 200
            assert (await client.get("/api/chat/t-a-1/state", headers={"Authorization": f"Bearer {buyer_a}"})).status_code == 200
            assert (await client.get("/api/history?user_id=buyer-a", headers={"Authorization": f"Bearer {admin}"})).status_code == 200


@pytest.mark.asyncio
async def test_hitl_rbac_separation_of_duties():
    buyer_a = create_access_token("buyer-a", "采购A", "buyer", secret=TEST_SECRET)
    approver = create_access_token("approver-1", "审批主管", "approver", secret=TEST_SECRET)

    async def fake_stream_resp(**kwargs):
        yield f"event: done\ndata: {json.dumps({'thread_id': kwargs['thread_id'], 'owner': kwargs['user_id']})}\n\n"

    with ExitStack() as stack:
        stack.enter_context(patch.object(agent_loader, "initialize", AsyncMock()))
        stack.enter_context(
            patch.object(
                agent_loader,
                "get_conversation_user_id",
                AsyncMock(side_effect=lambda tid: "buyer-a" if tid == "t-hitl-1" else None),
            )
        )
        stack.enter_context(patch("src.api_view.api.chat.stream_chat_response", side_effect=fake_stream_resp))

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 不存在的会话 -> 404
            r_missing = await client.post(
                "/api/chat/not-exist/resume",
                headers={"Authorization": f"Bearer {approver}"},
                json={"resume": {"decisions": [{"type": "approve"}]}},
            )
            assert r_missing.status_code == 404

            # buyer 试图 approve 自己的单 -> 403 职责分离拦截
            r_self_approve = await client.post(
                "/api/chat/t-hitl-1/resume",
                headers={"Authorization": f"Bearer {buyer_a}"},
                json={"resume": {"decisions": [{"type": "approve"}]}},
            )
            assert r_self_approve.status_code == 403

            # buyer 对自己的单执行 reject -> 200 允许撤回/拒绝
            r_self_reject = await client.post(
                "/api/chat/t-hitl-1/resume",
                headers={"Authorization": f"Bearer {buyer_a}"},
                json={"resume": {"decisions": [{"type": "reject"}]}},
            )
            assert r_self_reject.status_code == 200

            # approver 批准订单 -> 200 放行
            r_approver = await client.post(
                "/api/chat/t-hitl-1/resume",
                headers={"Authorization": f"Bearer {approver}"},
                json={"resume": {"decisions": [{"type": "approve"}]}},
            )
            assert r_approver.status_code == 200


@pytest.mark.asyncio
async def test_download_path_traversal_and_cors_whitelist():
    buyer = create_access_token("buyer-01", "采购A", "buyer", secret=TEST_SECRET)
    ok_file = DOWNLOAD_DIR / "_p6_test_chart.txt"
    ok_file.write_text("chart-data", encoding="utf-8")

    with tempfile.NamedTemporaryFile("w", delete=False) as outside_tmp:
        outside_tmp.write("secret-outside")
        outside_path = Path(outside_tmp.name)

    symlink_file = DOWNLOAD_DIR / "_p6_test_escape_link.txt"
    if symlink_file.exists() or symlink_file.is_symlink():
        symlink_file.unlink()
    symlink_file.symlink_to(outside_path)

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 未鉴权下载 -> 401
            assert (await client.get(f"/api/download/{ok_file.name}")).status_code == 401

            # 合法下载 -> 200
            r_ok = await client.get(
                f"/api/download/{ok_file.name}",
                headers={"Authorization": f"Bearer {buyer}"},
            )
            assert r_ok.status_code == 200
            assert r_ok.text == "chart-data"

            # 路径穿越 / %2f / 符号链接逃逸 -> 400 / 403 / 404 (绝不能 200)
            for malicious in ["../.env", "..%2f.env", "..\\secret.txt", symlink_file.name]:
                r_bad = await client.get(
                    f"/api/download/{malicious}",
                    headers={"Authorization": f"Bearer {buyer}"},
                )
                assert r_bad.status_code in {400, 403, 404}, f"{malicious} -> {r_bad.status_code}"

            # CORS 白名单校验
            r_cors_ok = await client.options(
                "/api/auth/me",
                headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"},
            )
            assert r_cors_ok.headers.get("access-control-allow-origin") == "http://localhost:3000"

            r_cors_bad = await client.options(
                "/api/auth/me",
                headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "GET"},
            )
            assert "access-control-allow-origin" not in r_cors_bad.headers
    finally:
        ok_file.unlink(missing_ok=True)
        symlink_file.unlink(missing_ok=True)
        outside_path.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_web_rate_limiter_boundaries_and_lru():
    limiter = WebRateLimiter(rate_per_sec=0.0001, burst=3, max_inflight=5, max_buckets=3)
    for _ in range(3):
        ok, reason = await limiter.acquire("user:u1")
        assert ok and reason == "admitted"
        await limiter.release()

    # 第 4 次超过 burst=3 -> tenant_rate_limit_exceeded
    ok4, reason4 = await limiter.acquire("user:u1")
    assert not ok4 and reason4 == "tenant_rate_limit_exceeded"

    # 全局并发上限 max_inflight=2 验证
    conc_limiter = WebRateLimiter(rate_per_sec=100.0, burst=100, max_inflight=2, max_buckets=10)
    assert (await conc_limiter.acquire("u1")) == (True, "admitted")
    assert (await conc_limiter.acquire("u2")) == (True, "admitted")
    assert (await conc_limiter.acquire("u3")) == (False, "global_concurrency_saturated")
    await conc_limiter.release()
    assert (await conc_limiter.acquire("u3")) == (True, "admitted")

    # LRU 桶上限验证：max_buckets=3，依次写入 4 个租户后驻留数仍为 3
    for uid in ["a", "b", "c", "d"]:
        await limiter.acquire(f"user:{uid}")
        await limiter.release()
    snap = limiter.snapshot()
    assert snap["active_buckets"] == 3
    assert snap["evicted_buckets"] >= 1


@pytest.mark.asyncio
async def test_agent_loader_lru_eviction_respects_active_locks():
    agent_loader._store = object()
    agent_loader.max_sessions = 3
    agent_loader.evicted_count = 0

    with patch.object(agent_loader, "_build_agent_for_user", side_effect=lambda uid, _un: f"agent-{uid}"):
        s1 = await agent_loader.get_session("u1")
        s2 = await agent_loader.get_session("u2")
        s3 = await agent_loader.get_session("u3")

        # 给最老的 u1 上运行锁，并访问一次 u2 使其更新活跃顺序，此时空闲最久的是 u3 -> 错：顺序是 u1(locked), u3, u2
        await s1.run_lock.acquire()
        try:
            await agent_loader.get_session("u2")  # move u2 to MRU -> order: u1(locked), u3, u2
            s4 = await agent_loader.get_session("u4")
            assert s4.user_id == "u4"
            assert "u1" in agent_loader._sessions, "正在执行中的锁住会话绝不能被淘汰"
            assert "u3" not in agent_loader._sessions, "最久未用且空闲的 u3 应被 LRU 淘汰"
            assert len(agent_loader._sessions) == 3
            assert agent_loader.evicted_count == 1
        finally:
            s1.run_lock.release()


def test_sandbox_fail_closed_by_default(monkeypatch: pytest.MonkeyPatch):
    from src.agent.backends import sandbox_setup
    from src.agent.main_agent import create_main_agent

    monkeypatch.delenv("ALLOW_UNSAFE_LOCAL_SHELL", raising=False)
    monkeypatch.delenv("ALLOW_UNSAFE_BASIC_SANDBOX", raising=False)

    # 1. Docker 不可用时 create_main_agent 必须拒绝回退到 LocalShell
    with patch("src.agent.backends.sandbox_manager.sandbox_manager.get_sandbox", side_effect=RuntimeError("docker down")):
        with pytest.raises(RuntimeError, match="refusing unsafe LocalShell fallback"):
            create_main_agent()

    # 2. 安全参数建容器失败时 create_secure_sandbox 必须拒绝回退到无限制基础容器
    class _FailingContainers:
        def get(self, _name):
            raise sandbox_setup.docker.errors.NotFound("missing")

        def run(self, **_kwargs):
            raise RuntimeError("seccomp unsupported")

    fake_client = SimpleNamespace(containers=_FailingContainers(), close=lambda: None)
    with patch.object(sandbox_setup.docker, "from_env", return_value=fake_client):
        with pytest.raises(RuntimeError, match="refusing unsafe basic fallback"):
            sandbox_setup.create_secure_sandbox(sandbox_setup.SandboxConfig(use_seccomp=False))
