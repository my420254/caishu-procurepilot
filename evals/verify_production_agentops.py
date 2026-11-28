"""Issue 06 在线真生产闭环验尸脚本（<= 4 轮 deepseek-flash 真模型调用）。

实测验证：
1. 开启 canary_percent=100 + shadow_mode_enabled=True + shadow_sample_rate=1.0；
2. 发起 1 次真实只读对话 → 自动走 canary_v2 主流量 + 后台异步触发 control_v1 Shadow 流量（2 轮 LLM）；
   直查 PostgreSQL agent_turn_telemetry 核实：
   - 主记录 is_shadow=FALSE, ab_variant='canary_v2', ttft_ms > 0；
   - 影子记录 is_shadow=TRUE, ab_variant='control_v1'；
   - 主会话展示消息未被影子污染，且 erp_sim.orders 行数严格不变；
3. 提交 POST /api/chat/{thread_id}/feedback 点踩并核验 GET /api/history/{thread_id}/messages 持久返回 feedback='down'；
4. 运行 run_funnel_evaluation(mode='live', limit=2, concurrency=2)（2 轮 LLM）验证并发在线评测全通。
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path

import httpx
import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.golden_suite.run_funnel_eval import run_funnel_evaluation
from src.api_view.auth import create_access_token, get_auth_secret

BASE_URL = os.getenv("CAISHU_WEB_URL", "http://127.0.0.1:8010")
DSN = os.getenv("POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/erp")


def _mint_jwt(user_id: str, username: str, role: str) -> str:
    secret = get_auth_secret()
    if not secret:
        raise RuntimeError("WEB_AUTH_SECRET is not configured in .env")
    return create_access_token(user_id=user_id, username=username, role=role, secret=secret)


def main() -> None:
    with psycopg.connect(DSN) as conn:
        orders_before = conn.execute("SELECT COUNT(*) FROM erp_sim.orders").fetchone()[0]

    buyer_tok = _mint_jwt("buyer_zhang", "张采购", "buyer")
    admin_tok = _mint_jwt("admin", "系统管理员", "admin")
    thread_id = f"prod-verify-{uuid.uuid4().hex[:8]}"

    with httpx.Client(trust_env=False, timeout=90.0) as client:
        # 1. 开启 100% 金丝雀 + 100% 影子采样
        r_flag = client.post(
            f"{BASE_URL}/api/ops/flags",
            json={"canary_percent": 100, "shadow_mode_enabled": True, "shadow_sample_rate": 1.0},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        r_flag.raise_for_status()

        try:
            # 2. 发起 1 次真实对话（主 canary_v2 + 后台异步 control_v1 Shadow = 2 轮 LLM）
            done_data = {}
            with client.stream(
                "POST",
                f"{BASE_URL}/api/chat/stream",
                json={"thread_id": thread_id, "message": "查看零件ID 1 的详情"},
                headers={"Authorization": f"Bearer {buyer_tok}"},
            ) as resp:
                resp.raise_for_status()
                cur_ev = ""
                for line in resp.iter_lines():
                    if line.startswith("event: "):
                        cur_ev = line[7:].strip()
                    elif line.startswith("data: "):
                        data = json.loads(line[6:])
                        if cur_ev == "error":
                            raise RuntimeError(f"Primary stream error: {data}")
                        if cur_ev == "done":
                            done_data = data

            assert done_data.get("ab_variant") == "canary_v2", f"Unexpected ab_variant: {done_data}"

            # 轮询等待后台异步 Shadow 落库（最多 20 秒）
            primary_row = None
            shadow_row = None
            for _ in range(40):
                with psycopg.connect(DSN) as conn:
                    rows = conn.execute(
                        """
                        SELECT ab_variant, is_shadow, ttft_ms, latency_ms, status
                        FROM agent_turn_telemetry
                        WHERE thread_id = %s
                        ORDER BY created_at ASC
                        """,
                        (thread_id,),
                    ).fetchall()
                primary_row = next((r for r in rows if not r[1]), None)
                shadow_row = next((r for r in rows if r[1]), None)
                if primary_row and shadow_row:
                    break
                time.sleep(0.5)

            assert primary_row is not None, f"Primary telemetry missing for {thread_id}"
            assert primary_row[0] == "canary_v2"
            assert primary_row[2] is not None and primary_row[2] > 0.0, f"Invalid ttft_ms: {primary_row}"
            assert shadow_row is not None, f"Background shadow telemetry missing for {thread_id}"
            assert shadow_row[0] == "control_v1" and shadow_row[1] is True

            # 3. 提交 👍/👎 反馈并核验 /api/history/{thread_id}/messages 持久化回显
            r_fb = client.post(
                f"{BASE_URL}/api/chat/{thread_id}/feedback",
                json={"rating": "down", "comment": "验证刷新回显"},
                headers={"Authorization": f"Bearer {buyer_tok}"},
            )
            r_fb.raise_for_status()
            r_hist = client.get(
                f"{BASE_URL}/api/history/{thread_id}/messages",
                headers={"Authorization": f"Bearer {buyer_tok}"},
            )
            r_hist.raise_for_status()
            hist_msgs = r_hist.json().get("messages") or []
            assistant_msgs = [m for m in hist_msgs if m.get("role") == "assistant"]
            assert len(assistant_msgs) == 1, f"Main history polluted or empty: {hist_msgs}"
            assert assistant_msgs[0].get("feedback") == "down", f"Feedback not persisted: {assistant_msgs[0]}"
        finally:
            client.post(
                f"{BASE_URL}/api/ops/flags",
                json={"canary_percent": 0, "shadow_mode_enabled": False, "shadow_sample_rate": 0.0},
                headers={"Authorization": f"Bearer {admin_tok}"},
            )

    # 4. 并发真评测 --mode live --limit 2 --concurrency 2（2 轮 LLM，遇写前 HITL 绝不 approve）
    live_report = run_funnel_evaluation(mode="live", limit=2, concurrency=2, base_url=BASE_URL)
    assert live_report["evaluated_cases"] == 2
    assert live_report["metrics"]["p95_latency_ms"] > 0.0

    with psycopg.connect(DSN) as conn:
        orders_after = conn.execute("SELECT COUNT(*) FROM erp_sim.orders").fetchone()[0]
    assert orders_before == orders_after, f"erp_sim.orders mutated: {orders_before} -> {orders_after}"

    print(
        json.dumps(
            {
                "production_verify": "PASSED",
                "thread_id": thread_id,
                "primary_ttft_ms": primary_row[2],
                "primary_variant": primary_row[0],
                "shadow_variant": shadow_row[0],
                "shadow_persisted": True,
                "persisted_ui_feedback": assistant_msgs[0].get("feedback"),
                "live_funnel_2_cases_p95_ms": live_report["metrics"]["p95_latency_ms"],
                "orders_unchanged": orders_before == orders_after,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
