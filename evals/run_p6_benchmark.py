"""P6 真实网关鉴权、并发限流、RBAC 拦截与 LRU 内存有界实测脚本。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections import Counter, OrderedDict
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.api_view.agent_loader import agent_loader
from src.api_view.auth import create_access_token
from src.api_view.rate_limit import web_rate_limiter
from src.api_view.web_config import close_pg_pool
from src.api_view.web_main import app


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


async def bench_jwt_auth(client: httpx.AsyncClient, token: str, n: int = 1000) -> dict[str, float | int]:
    latencies_ms: list[float] = []
    ok = 0
    t_start = time.perf_counter()
    for _ in range(n):
        t0 = time.perf_counter()
        resp = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        if resp.status_code == 200:
            ok += 1
    total_s = time.perf_counter() - t_start
    latencies_ms.sort()
    return {
        "requests": n,
        "ok_200": ok,
        "total_seconds": round(total_s, 4),
        "rps": round(n / total_s, 2),
        "p50_ms": round(_percentile(latencies_ms, 50), 3),
        "p95_ms": round(_percentile(latencies_ms, 95), 3),
        "p99_ms": round(_percentile(latencies_ms, 99), 3),
    }


async def bench_rbac_and_rate_limit_50(secret: str) -> dict[str, object]:
    """50 并发混合压测（max_inflight=64）：验证正常流(200)、未鉴权(401)、越权自批(403)、单租户超频(429)。"""
    web_rate_limiter.reset(rate_per_sec=0.35, burst=8, max_inflight=64, max_buckets=1000)

    buyers = [
        create_access_token(f"buyer-{i}", f"采购员{i}", "buyer", secret=secret)
        for i in range(10)
    ]
    spam_buyer = create_access_token("spam-buyer", "刷单用户", "buyer", secret=secret)
    approver = create_access_token("approver-1", "审批主管", "approver", secret=secret)

    owners = {f"thread-hitl-{i}": f"buyer-{i}" for i in range(10)}
    owners["thread-spam"] = "spam-buyer"

    async def fake_save_conv(thread_id: str, user_id: str, title: str = ""):
        del title
        owners.setdefault(thread_id, user_id)

    async def fake_get_owner(thread_id: str):
        return owners.get(thread_id)

    async def fake_stream_resp(**kwargs):
        await asyncio.sleep(0.02)
        yield f"event: done\ndata: {json.dumps({'thread_id': kwargs['thread_id'], 'owner': kwargs['user_id']})}\n\n"

    status_counts: Counter[int] = Counter()
    latencies_ms: list[float] = []

    with ExitStack() as stack:
        stack.enter_context(patch.object(agent_loader, "initialize", AsyncMock()))
        stack.enter_context(patch.object(agent_loader, "save_conversation", AsyncMock(side_effect=fake_save_conv)))
        stack.enter_context(patch.object(agent_loader, "get_conversation_user_id", AsyncMock(side_effect=fake_get_owner)))
        stack.enter_context(patch("src.api_view.api.chat.stream_chat_response", side_effect=fake_stream_resp))

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            async def send_req(method: str, path: str, headers: dict[str, str], payload: dict):
                t0 = time.perf_counter()
                resp = await client.request(method, path, headers=headers, json=payload)
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                status_counts[resp.status_code] += 1

            tasks = []
            # 24 个并发合法流请求 -> 200
            for i in range(24):
                tok = buyers[i % len(buyers)]
                tasks.append(
                    send_req(
                        "POST",
                        "/api/chat/stream",
                        {"Authorization": f"Bearer {tok}"},
                        {"message": f"查采购单 {i}", "thread_id": f"thread-conc-{i}"},
                    )
                )
            # 12 个同用户瞬间连发 -> burst=8 放行 8 次(200) + 拦截 4 次(429)
            for i in range(12):
                tasks.append(
                    send_req(
                        "POST",
                        "/api/chat/stream",
                        {"Authorization": f"Bearer {spam_buyer}"},
                        {"message": f"连发 {i}", "thread_id": f"thread-spam-{i}"},
                    )
                )
            # 6 个无令牌请求 -> 401
            for i in range(6):
                tasks.append(
                    send_req(
                        "POST",
                        "/api/chat/stream",
                        {},
                        {"message": "无鉴权探测", "thread_id": f"thread-unauth-{i}"},
                    )
                )
            # 4 个普通采购员自批请求 -> 403
            for i in range(4):
                tasks.append(
                    send_req(
                        "POST",
                        f"/api/chat/thread-hitl-{i}/resume",
                        {"Authorization": f"Bearer {buyers[i]}"},
                        {"resume": {"decisions": [{"type": "approve"}]}},
                    )
                )
            # 4 个审批主管合法审批请求 -> 200
            for i in range(4):
                tasks.append(
                    send_req(
                        "POST",
                        f"/api/chat/thread-hitl-{i}/resume",
                        {"Authorization": f"Bearer {approver}"},
                        {"resume": {"decisions": [{"type": "approve"}]}},
                    )
                )

            t_all = time.perf_counter()
            await asyncio.gather(*tasks)
            elapsed_s = time.perf_counter() - t_all

    latencies_ms.sort()
    snap = web_rate_limiter.snapshot()
    return {
        "total_requests": len(tasks),
        "elapsed_seconds": round(elapsed_s, 4),
        "status_counts": dict(sorted(status_counts.items())),
        "p50_ms": round(_percentile(latencies_ms, 50), 3),
        "p95_ms": round(_percentile(latencies_ms, 95), 3),
        "inflight_after": snap["inflight"],
        "zero_slot_leak": snap["inflight"] == 0,
    }


async def bench_concurrency_saturation_32(secret: str) -> dict[str, object]:
    """32 并发饱和压测（max_inflight=16）：验证精准放行 16 条、503 保护 16 条且槽位完全回收。"""
    web_rate_limiter.reset(rate_per_sec=100.0, burst=100, max_inflight=16, max_buckets=1000)
    buyers = [
        create_access_token(f"sat-buyer-{i}", f"压测采购员{i}", "buyer", secret=secret)
        for i in range(32)
    ]

    async def fake_stream_resp(**kwargs):
        await asyncio.sleep(0.03)
        yield f"event: done\ndata: {json.dumps({'thread_id': kwargs['thread_id']})}\n\n"

    status_counts: Counter[int] = Counter()
    latencies_ms: list[float] = []
    with ExitStack() as stack:
        stack.enter_context(patch.object(agent_loader, "initialize", AsyncMock()))
        stack.enter_context(patch.object(agent_loader, "save_conversation", AsyncMock()))
        stack.enter_context(patch.object(agent_loader, "get_conversation_user_id", AsyncMock(return_value=None)))
        stack.enter_context(patch("src.api_view.api.chat.stream_chat_response", side_effect=fake_stream_resp))

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            async def send_one(idx: int):
                t0 = time.perf_counter()
                resp = await client.post(
                    "/api/chat/stream",
                    headers={"Authorization": f"Bearer {buyers[idx]}"},
                    json={"message": f"并发 {idx}", "thread_id": f"sat-thread-{idx}"},
                )
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                status_counts[resp.status_code] += 1

            t_all = time.perf_counter()
            await asyncio.gather(*(send_one(i) for i in range(32)))
            elapsed_s = time.perf_counter() - t_all

    latencies_ms.sort()
    snap = web_rate_limiter.snapshot()
    return {
        "total_requests": 32,
        "max_inflight": 16,
        "elapsed_seconds": round(elapsed_s, 4),
        "status_counts": dict(sorted(status_counts.items())),
        "p50_ms": round(_percentile(latencies_ms, 50), 3),
        "p95_ms": round(_percentile(latencies_ms, 95), 3),
        "inflight_after": snap["inflight"],
        "zero_slot_leak": snap["inflight"] == 0,
    }


async def bench_agent_loader_lru() -> dict[str, int | bool]:
    orig_sessions = agent_loader._sessions
    orig_max = agent_loader.max_sessions
    orig_evicted = agent_loader.evicted_count
    orig_store = agent_loader._store
    try:
        agent_loader._sessions = OrderedDict()
        agent_loader._store = object()
        agent_loader.max_sessions = 32
        agent_loader.evicted_count = 0

        with patch.object(agent_loader, "_build_agent_for_user", side_effect=lambda uid, _un: f"agent-{uid}"):
            for i in range(100):
                await agent_loader.get_session(f"bench-user-{i}")

        resident = len(agent_loader._sessions)
        evicted = agent_loader.evicted_count
        return {
            "simulated_users": 100,
            "max_sessions": 32,
            "resident_sessions": resident,
            "evicted_sessions": evicted,
            "bounded_ok": resident <= 32 and evicted == 68,
        }
    finally:
        agent_loader._sessions = orig_sessions
        agent_loader.max_sessions = orig_max
        agent_loader.evicted_count = orig_evicted
        agent_loader._store = orig_store


async def main() -> None:
    secret = "p6-bench-secret-2026"
    os.environ["WEB_AUTH_REQUIRED"] = "true"
    os.environ["WEB_AUTH_SECRET"] = secret

    try:
        tok = create_access_token("bench-buyer", "压测采购员", "buyer", secret=secret)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            jwt_stats = await bench_jwt_auth(client, tok, n=1000)

        rbac_rl_stats = await bench_rbac_and_rate_limit_50(secret)
        sat_stats = await bench_concurrency_saturation_32(secret)
        lru_stats = await bench_agent_loader_lru()

        report = {
            "jwt_auth_benchmark": jwt_stats,
            "mixed_rbac_rate_limit_50": rbac_rl_stats,
            "concurrency_saturation_32": sat_stats,
            "agent_loader_lru_100": lru_stats,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        await close_pg_pool()


if __name__ == "__main__":
    asyncio.run(main())
