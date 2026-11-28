"""生产级轮次遥测、隐式/显式负向信号识别与在线 A/B 代理指标聚合模块。"""
from __future__ import annotations

import re
import uuid
from typing import Any, Literal, Sequence

from psycopg.types.json import Jsonb

from .log_utils import agent_logger
from .observability import redact_payload

_NEGATIVE_CUE_RE = re.compile(
    r"(?:不对|理解错了|不是这个|搞错了|重新来|重来|答非所问|胡说|乱写|查错了|选错工具|没听懂)"
)
_ALNUM_ID_RE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+|\b\d{2,}\b")
_PUNCT_WS_RE = re.compile(r"[\s，。！？、,.;:：；!?\"'()（）【】\[\]]+")


def detect_negative_cue(query: str) -> bool:
    """确定性检测用户回复中是否包含纠错或明确不满表达。"""
    return bool(_NEGATIVE_CUE_RE.search(query or ""))


def _char_bigrams(text: str) -> set[str]:
    clean = _PUNCT_WS_RE.sub("", (text or "").lower())
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def detect_rephrase(prev_query: str, curr_query: str) -> bool:
    """检测相邻两轮是否属于高重合度同义重述追问（排除纯单号/ID 翻页切换）。"""
    p_clean = _PUNCT_WS_RE.sub("", (prev_query or "").strip())
    c_clean = _PUNCT_WS_RE.sub("", (curr_query or "").strip())
    if len(p_clean) < 4 or len(c_clean) < 4:
        return False

    # 若两句都带明确业务编号/数字ID且互不相同（如 PO-101 vs PO-102），属于正常逐笔查询而非重述
    p_ids = set(_ALNUM_ID_RE.findall((prev_query or "").upper()))
    c_ids = set(_ALNUM_ID_RE.findall((curr_query or "").upper()))
    if p_ids and c_ids and p_ids != c_ids:
        return False

    bg_prev = _char_bigrams(p_clean)
    bg_curr = _char_bigrams(c_clean)
    if not bg_prev or not bg_curr:
        return False
    jaccard = len(bg_prev & bg_curr) / float(len(bg_prev | bg_curr))
    return jaccard >= 0.45


def estimate_tokens(text: str) -> int:
    """基于 UTF-8 字节与字符混合长度的稳定 Token 估算（无外部 tokenizer 依赖）。"""
    if not text:
        return 0
    return max(1, int(len(text.encode("utf-8")) / 2.6))


def record_turn_telemetry(
    pool: Any,
    *,
    turn_id: str,
    thread_id: str,
    user_id: str,
    role: str,
    ab_variant: str,
    user_query: str,
    assistant_preview: str,
    ttft_ms: float | None,
    latency_ms: float | None,
    token_estimate: int,
    tool_calls: Sequence[dict[str, Any]],
    tool_error_count: int = 0,
    loop_guard_tripped: bool = False,
    status: str = "completed",
    hitl_interrupted: bool = False,
    is_shadow: bool = False,
) -> dict[str, Any]:
    """写入本轮脱敏遥测，并自动检测隐式重述/负向纠错反标上一轮问题轮次。"""
    safe_query = str(redact_payload(user_query or ""))[:1000]
    safe_preview = str(redact_payload(assistant_preview or ""))[:1000]
    safe_tools = redact_payload(list(tool_calls or []))
    neg_cue = detect_negative_cue(user_query)
    rephrase = False

    if pool is not None:
        try:
            with pool.connection() as conn:
                if not is_shadow:
                    prev_row = conn.execute(
                        """
                        SELECT turn_id, user_query
                        FROM agent_turn_telemetry
                        WHERE thread_id = %s AND is_shadow = FALSE AND turn_id <> %s
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        (thread_id, turn_id),
                    ).fetchone()
                    if prev_row:
                        prev_turn_id, prev_query = prev_row[0], prev_row[1] or ""
                        rephrase = detect_rephrase(prev_query, user_query)
                        if rephrase or neg_cue:
                            conn.execute(
                                """
                                UPDATE agent_turn_telemetry
                                SET implicit_rephrase = implicit_rephrase OR %s,
                                    implicit_negative_cue = implicit_negative_cue OR %s,
                                    updated_at = NOW()
                                WHERE turn_id = %s
                                """,
                                (rephrase, neg_cue, prev_turn_id),
                            )

                conn.execute(
                    """
                    INSERT INTO agent_turn_telemetry (
                        turn_id, thread_id, user_id, role, ab_variant, is_shadow,
                        user_query, assistant_preview, ttft_ms, latency_ms, token_estimate,
                        tool_calls, tool_error_count, loop_guard_tripped, status,
                        hitl_interrupted, hitl_resolved, implicit_rephrase, implicit_negative_cue,
                        created_at, updated_at
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, FALSE, %s, %s,
                        NOW(), NOW()
                    )
                    ON CONFLICT (turn_id) DO UPDATE SET
                        assistant_preview = EXCLUDED.assistant_preview,
                        latency_ms = EXCLUDED.latency_ms,
                        tool_calls = EXCLUDED.tool_calls,
                        tool_error_count = EXCLUDED.tool_error_count,
                        loop_guard_tripped = EXCLUDED.loop_guard_tripped,
                        status = EXCLUDED.status,
                        hitl_interrupted = EXCLUDED.hitl_interrupted,
                        updated_at = NOW()
                    """,
                    (
                        turn_id,
                        thread_id,
                        user_id,
                        role,
                        ab_variant,
                        is_shadow,
                        safe_query,
                        safe_preview,
                        ttft_ms,
                        latency_ms,
                        int(token_estimate),
                        Jsonb(safe_tools),
                        int(tool_error_count),
                        bool(loop_guard_tripped),
                        status,
                        bool(hitl_interrupted),
                        rephrase,
                        neg_cue,
                    ),
                )
        except Exception as exc:
            agent_logger.warning(f"Telemetry write failed (non-blocking): {exc}")

    return {
        "turn_id": turn_id,
        "implicit_rephrase": rephrase,
        "implicit_negative_cue": neg_cue,
    }


def mark_hitl_resolved(pool: Any, thread_id: str) -> None:
    """当用户通过 /resume 完成审批恢复时，标记最近一次中断轮次已解决。"""
    if pool is None:
        return
    try:
        with pool.connection() as conn:
            conn.execute(
                """
                UPDATE agent_turn_telemetry
                SET hitl_resolved = TRUE, updated_at = NOW()
                WHERE turn_id = (
                    SELECT turn_id FROM agent_turn_telemetry
                    WHERE thread_id = %s AND hitl_interrupted = TRUE
                    ORDER BY created_at DESC
                    LIMIT 1
                )
                """,
                (thread_id,),
            )
    except Exception as exc:
        agent_logger.warning(f"mark_hitl_resolved failed: {exc}")


def record_turn_feedback(
    pool: Any,
    *,
    thread_id: str,
    user_id: str,
    rating: Literal["up", "down"],
    message_id: str | None = None,
    comment: str = "",
) -> dict[str, Any]:
    """记录用户显式 👍/👎 反馈（先脱敏备注，再按 turn_id 或线程最新轮次更新/补建）。"""
    safe_comment = str(redact_payload(comment or ""))[:500]
    target_turn_id = message_id or ""
    if pool is not None:
        with pool.connection() as conn:
            if target_turn_id:
                res = conn.execute(
                    """
                    UPDATE agent_turn_telemetry
                    SET explicit_rating = %s, feedback_comment = %s, updated_at = NOW()
                    WHERE thread_id = %s AND turn_id = %s
                    RETURNING turn_id
                    """,
                    (rating, safe_comment, thread_id, target_turn_id),
                ).fetchone()
                if res:
                    return {"turn_id": res[0], "rating": rating}

            latest = conn.execute(
                """
                SELECT turn_id FROM agent_turn_telemetry
                WHERE thread_id = %s AND is_shadow = FALSE
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (thread_id,),
            ).fetchone()
            if latest:
                conn.execute(
                    """
                    UPDATE agent_turn_telemetry
                    SET explicit_rating = %s, feedback_comment = %s, updated_at = NOW()
                    WHERE turn_id = %s
                    """,
                    (rating, safe_comment, latest[0]),
                )
                return {"turn_id": latest[0], "rating": rating}

            new_tid = target_turn_id or str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO agent_turn_telemetry (
                    turn_id, thread_id, user_id, explicit_rating, feedback_comment, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, NOW(), NOW())
                ON CONFLICT (turn_id) DO UPDATE SET
                    explicit_rating = EXCLUDED.explicit_rating,
                    feedback_comment = EXCLUDED.feedback_comment,
                    updated_at = NOW()
                """,
                (new_tid, thread_id, user_id, rating, safe_comment),
            )
            return {"turn_id": new_tid, "rating": rating}
    return {"turn_id": target_turn_id or str(uuid.uuid4()), "rating": rating}


def fetch_telemetry_rows(pool: Any, limit: int = 1000) -> list[dict[str, Any]]:
    """从 PostgreSQL 读取最近轮次遥测行。"""
    if pool is None:
        return []
    with pool.connection() as conn:
        rows = conn.execute(
            """
            SELECT turn_id, thread_id, user_id, role, ab_variant, is_shadow,
                   user_query, assistant_preview, ttft_ms, latency_ms, token_estimate,
                   tool_calls, tool_error_count, loop_guard_tripped, status,
                   hitl_interrupted, hitl_resolved, implicit_rephrase, implicit_negative_cue,
                   explicit_rating, feedback_comment, created_at
            FROM agent_turn_telemetry
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (max(1, min(5000, int(limit))),),
        ).fetchall()
    keys = [
        "turn_id", "thread_id", "user_id", "role", "ab_variant", "is_shadow",
        "user_query", "assistant_preview", "ttft_ms", "latency_ms", "token_estimate",
        "tool_calls", "tool_error_count", "loop_guard_tripped", "status",
        "hitl_interrupted", "hitl_resolved", "implicit_rephrase", "implicit_negative_cue",
        "explicit_rating", "feedback_comment", "created_at",
    ]
    return [dict(zip(keys, r)) for r in rows]


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(pct * len(s))))
    return round(float(s[idx]), 2)


def compute_ops_metrics(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """按 ab_variant 聚合在线技术指标与业务代理指标。"""
    primary_rows = [r for r in rows if not r.get("is_shadow")]
    shadow_rows = [r for r in rows if r.get("is_shadow")]

    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in primary_rows:
        var = str(r.get("ab_variant") or "control_v1")
        grouped.setdefault(var, []).append(r)

    def _agg_bucket(items: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(items)
        if n == 0:
            return {
                "turn_count": 0,
                "error_rate": 0.0,
                "loop_guard_rate": 0.0,
                "p50_latency_ms": 0.0,
                "p95_latency_ms": 0.0,
                "p95_ttft_ms": 0.0,
                "avg_token_estimate": 0.0,
                "rephrase_rate": 0.0,
                "negative_cue_rate": 0.0,
                "hitl_interrupt_count": 0,
                "hitl_abandonment_rate": 0.0,
                "feedback_count": 0,
                "thumbs_up_rate": 0.0,
                "thumbs_down_rate": 0.0,
            }
        latencies = [float(i["latency_ms"]) for i in items if i.get("latency_ms") is not None]
        ttfts = [float(i["ttft_ms"]) for i in items if i.get("ttft_ms") is not None]
        tokens = [int(i.get("token_estimate") or 0) for i in items]
        errors = sum(1 for i in items if i.get("status") == "failed" or int(i.get("tool_error_count") or 0) > 0)
        loops = sum(1 for i in items if i.get("loop_guard_tripped"))
        rephrases = sum(1 for i in items if i.get("implicit_rephrase"))
        neg_cues = sum(1 for i in items if i.get("implicit_negative_cue"))
        hitl_rows = [i for i in items if i.get("hitl_interrupted")]
        hitl_abandoned = sum(1 for i in hitl_rows if not i.get("hitl_resolved"))
        rated = [i for i in items if i.get("explicit_rating") in {"up", "down"}]
        ups = sum(1 for i in rated if i.get("explicit_rating") == "up")
        downs = sum(1 for i in rated if i.get("explicit_rating") == "down")
        return {
            "turn_count": n,
            "error_rate": round(errors / n, 4),
            "loop_guard_rate": round(loops / n, 4),
            "p50_latency_ms": _percentile(latencies, 0.50),
            "p95_latency_ms": _percentile(latencies, 0.95),
            "p95_ttft_ms": _percentile(ttfts, 0.95),
            "avg_token_estimate": round(sum(tokens) / n, 2),
            "rephrase_rate": round(rephrases / n, 4),
            "negative_cue_rate": round(neg_cues / n, 4),
            "hitl_interrupt_count": len(hitl_rows),
            "hitl_abandonment_rate": round(hitl_abandoned / len(hitl_rows), 4) if hitl_rows else 0.0,
            "feedback_count": len(rated),
            "thumbs_up_rate": round(ups / len(rated), 4) if rated else 0.0,
            "thumbs_down_rate": round(downs / len(rated), 4) if rated else 0.0,
        }

    return {
        "total_turns": len(primary_rows),
        "shadow_turns": len(shadow_rows),
        "overall": _agg_bucket(primary_rows),
        "by_variant": {k: _agg_bucket(v) for k, v in sorted(grouped.items())},
    }
