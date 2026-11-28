"""Issue 06 在线真链路节俭验尸脚本（<= 3 轮 deepseek-flash 真模型调用）。

实测闭环：
1. Admin 热切 Sticky Canary 灰度 100% + buyer 越权 403 守卫；
2. 第 1 轮真模型只读快查（验证 ab_variant=canary_v2 透传与落库）；
3. 第 2 轮同会话纠错/重述追问（验证隐式负向信号反标与落库）；
4. 显式点踩 POST /api/chat/{thread_id}/feedback（含敏感手机号测试脱敏）；
5. Admin GET /api/ops/metrics 聚合核验 + 恢复 canary_percent=0；
6. PG 真库 Bad Case 挖掘脱敏（四维归因） + 写屏蔽沙箱重放（erp_sim.orders 零脏写）。
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

import httpx
import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.langfuse_flywheel import mine_bad_cases_from_pg
from evals.replay_bad_case import promote_to_golden_regression, replay_bad_case_in_sandbox
from src.api_view.auth import create_access_token, get_auth_secret

BASE_URL = os.getenv("CAISHU_WEB_URL", "http://127.0.0.1:8010")
DSN = os.getenv("POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/erp")


def _mint_jwt(user_id: str, username: str, role: str) -> str:
    secret = get_auth_secret()
    if not secret:
        raise RuntimeError("WEB_AUTH_SECRET is not configured in .env")
    return create_access_token(user_id=user_id, username=username, role=role, secret=secret)


def _stream_turn(client: httpx.Client, token: str, thread_id: str, message: str) -> dict:
    events: list[tuple[str, dict]] = []
    with client.stream(
        "POST",
        f"{BASE_URL}/api/chat/stream",
        json={"thread_id": thread_id, "message": message},
        headers={"Authorization": f"Bearer {token}"},
        timeout=90.0,
    ) as resp:
        resp.raise_for_status()
        cur_ev = ""
        for raw_line in resp.iter_lines():
            if raw_line.startswith("event: "):
                cur_ev = raw_line[7:].strip()
            elif raw_line.startswith("data: "):
                data = json.loads(raw_line[6:])
                events.append((cur_ev, data))
    done_ev = next((d for ev, d in events if ev == "done"), {})
    err_ev = next((d for ev, d in events if ev == "error"), None)
    tools = [d.get("name") for ev, d in events if ev == "tool_start"]
    return {"done": done_ev, "error": err_ev, "tools": tools}


def main() -> None:
    with psycopg.connect(DSN) as conn:
        orders_before = conn.execute("SELECT COUNT(*) FROM erp_sim.orders").fetchone()[0]

    with httpx.Client(trust_env=False) as client:
        buyer_tok = _mint_jwt("buyer_zhang", "张采购", "buyer")
        admin_tok = _mint_jwt("admin", "系统管理员", "admin")

        # 1. RBAC 权限验证 + Admin 热切 Canary 100%
        r403 = client.get(f"{BASE_URL}/api/ops/flags", headers={"Authorization": f"Bearer {buyer_tok}"})
        assert r403.status_code == 403, f"Expected 403 for buyer on /api/ops/flags, got {r403.status_code}"

        r_flag = client.post(
            f"{BASE_URL}/api/ops/flags",
            json={"canary_percent": 100, "candidate_variant": "canary_v2"},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        r_flag.raise_for_status()
        assert r_flag.json()["canary_percent"] == 100

        try:
            thread_id = f"live-ops-{uuid.uuid4().hex[:8]}"
            # 2. 第 1 轮真模型快查
            t1 = _stream_turn(client, buyer_tok, thread_id, "查看零件ID 1 的详情")
            assert t1["error"] is None, f"Turn 1 error: {t1['error']}"
            assert t1["done"].get("ab_variant") == "canary_v2", f"Unexpected ab_variant: {t1['done']}"
            assert "part_get" in t1["tools"], f"Expected part_get in {t1['tools']}"

            # 3. 第 2 轮同会话含纠错负向信号追问
            t2 = _stream_turn(client, buyer_tok, thread_id, "不对，查一下零件ID 1 的库存与单价详情")
            assert t2["error"] is None, f"Turn 2 error: {t2['error']}"

            # 4. 显式点踩（附带测试手机号验证二次脱敏）
            r_fb = client.post(
                f"{BASE_URL}/api/chat/{thread_id}/feedback",
                json={"rating": "down", "comment": "工具不够直观，联系 13800138000"},
                headers={"Authorization": f"Bearer {buyer_tok}"},
            )
            r_fb.raise_for_status()
            assert r_fb.json()["rating"] == "down"

            # 5. Admin 在线看板核验
            r_metrics = client.get(f"{BASE_URL}/api/ops/metrics", headers={"Authorization": f"Bearer {admin_tok}"})
            r_metrics.raise_for_status()
            metrics = r_metrics.json()
            can = metrics.get("by_variant", {}).get("canary_v2", {})
            assert can.get("turn_count", 0) >= 2, f"Telemetry missing canary_v2 turns: {metrics}"
            assert can.get("negative_cue_rate", 0) > 0, f"Implicit negative cue not recorded: {metrics}"
            assert can.get("thumbs_down_rate", 0) > 0, f"Explicit thumbs_down not recorded: {metrics}"
        finally:
            # 恢复默认灰度配置
            client.post(
                f"{BASE_URL}/api/ops/flags",
                json={"canary_percent": 0},
                headers={"Authorization": f"Bearer {admin_tok}"},
            )

    # 6. PG 真库挖掘脱敏 + 写屏蔽沙箱重放（零 erp_sim.orders 脏写）
    tmp_bad_path = ROOT / "evals" / "golden_suite" / "latest_live_bad_cases.jsonl"
    mined = mine_bad_cases_from_pg(output_path=tmp_bad_path, dsn=DSN, limit=20)
    assert any(r.get("thread_id") == thread_id for r in mined), f"Thread {thread_id} not mined from PG"
    raw_mined_text = tmp_bad_path.read_text(encoding="utf-8")
    assert "13800138000" not in raw_mined_text, "PII phone leaked in mined bad cases!"

    sample_for_replay = next(r for r in mined if r.get("thread_id") == thread_id)
    replay_res = replay_bad_case_in_sandbox(sample_for_replay)
    assert replay_res["shadow_shield_active"] is True

    # 验证回流至临时副本（不污染标准 200 基准配比），并确认 erp_sim.orders 零变化
    tmp_golden_copy = ROOT / "evals" / "golden_suite" / "latest_promoted_preview.jsonl"
    tmp_golden_copy.write_text((ROOT / "evals" / "golden_suite" / "golden_200.jsonl").read_text(encoding="utf-8"), encoding="utf-8")
    promo = promote_to_golden_regression([sample_for_replay], golden_path=tmp_golden_copy)
    assert promo["added_count"] == 1

    with psycopg.connect(DSN) as conn:
        orders_after = conn.execute("SELECT COUNT(*) FROM erp_sim.orders").fetchone()[0]
    assert orders_before == orders_after, f"Orders mutated during live verify: {orders_before} -> {orders_after}"

    print(
        json.dumps(
            {
                "live_verify": "PASSED",
                "thread_id": thread_id,
                "turn1_tools": t1["tools"],
                "turn1_ab_variant": t1["done"].get("ab_variant"),
                "canary_metrics": can,
                "mined_count": len(mined),
                "failure_category": sample_for_replay.get("failure_category"),
                "replay_shield_active": replay_res["shadow_shield_active"],
                "orders_unchanged": orders_before == orders_after,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
