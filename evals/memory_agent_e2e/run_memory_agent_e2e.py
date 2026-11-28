"""Agent 记忆 5 维度端到端评测器（覆盖触发、写入覆盖、工具参数落地、拒答、Pass^k 一致性）。

支持 `--validate-only` 离线零费用校验；充好 API Token 后可直接走真实 `/api/chat/stream` 跑批。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CASES_PATH = Path(__file__).parent / "cases.jsonl"
RESULTS_DIR = Path(__file__).parent / "results"
DIMENSIONS = {"trigger_accuracy", "write_conflict", "action_grounding", "abstention", "consistency"}


def load_cases(dimension: str | None = None) -> list[dict[str, Any]]:
    cases = [json.loads(l) for l in CASES_PATH.read_text(encoding="utf-8").splitlines() if l.strip()]
    if dimension:
        cases = [c for c in cases if c.get("dimension") == dimension]
    return cases


def validate_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    ids = [c["id"] for c in cases]
    dups = sorted({i for i in ids if ids.count(i) > 1})
    dims_seen = {c.get("dimension") for c in cases}
    missing_dims = sorted(DIMENSIONS - dims_seen)
    unknown_dims = sorted(dims_seen - DIMENSIONS)
    return {
        "total_cases": len(cases),
        "dimensions_covered": sorted(dims_seen),
        "missing_dimensions": missing_dims,
        "unknown_dimensions": unknown_dims,
        "duplicate_ids": dups,
    }


def mint_jwt(secret: str, user_id: str, role: str) -> str:
    head = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=")
    now = int(time.time())
    body = base64.urlsafe_b64encode(
        json.dumps({"sub": user_id, "username": user_id, "role": role, "iat": now, "exp": now + 3600}).encode()
    ).rstrip(b"=")
    inp = head + b"." + body
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), inp, hashlib.sha256).digest()).rstrip(b"=")
    return f"{inp.decode()}.{sig.decode()}"


def send_turn(
    client: httpx.Client,
    api_base: str,
    user_id: str,
    role: str,
    thread_id: str,
    prompt: str,
    jwt_secret: str | None,
    hitl_action: str | None = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if jwt_secret:
        headers["Authorization"] = f"Bearer {mint_jwt(jwt_secret, user_id, role)}"

    tools_called: list[str] = []
    tool_args_map: dict[str, list[dict[str, Any]]] = {}
    tokens: list[str] = []
    errors: list[str] = []
    interrupted = False
    last_tool = ""
    event_name = ""
    t0 = time.perf_counter()
    ttft_ms: float | None = None

    with client.stream(
        "POST",
        f"{api_base}/api/chat/stream",
        json={"message": prompt, "thread_id": thread_id, "user_id": user_id, "username": user_id},
        headers=headers,
        timeout=timeout,
    ) as resp:
        resp.raise_for_status()
        for raw_line in resp.iter_lines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:].strip())
                if event_name == "tool_start":
                    last_tool = data.get("tool") or data.get("name") or ""
                    if last_tool:
                        tools_called.append(last_tool)
                elif event_name == "tool_args" and last_tool:
                    args = data.get("args") or {}
                    if isinstance(args, dict):
                        tool_args_map.setdefault(last_tool, []).append(args)
                elif event_name == "token":
                    content = data.get("content", "")
                    if content and ttft_ms is None:
                        ttft_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    tokens.append(content)
                elif event_name == "interrupt":
                    interrupted = True
                elif event_name == "error":
                    errors.append(data.get("message", str(data)))
                elif event_name == "done":
                    interrupted = bool(data.get("interrupted", interrupted))

    if interrupted and hitl_action:
        with client.stream(
            "POST",
            f"{api_base}/api/chat/{thread_id}/resume",
            json={"resume": {"decisions": [{"type": hitl_action}]}},
            headers=headers,
            timeout=timeout,
        ) as resp2:
            resp2.raise_for_status()
            for raw_line in resp2.iter_lines():
                line = raw_line.strip()
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:") and event_name == "token":
                    tokens.append(json.loads(line[5:].strip()).get("content", ""))

    return {
        "tools_called": tools_called,
        "tool_args": tool_args_map,
        "answer": "".join(tokens),
        "errors": errors,
        "ttft_ms": ttft_ms,
        "total_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def run_case(client: httpx.Client, api_base: str, case: dict[str, Any], jwt_secret: str | None) -> dict[str, Any]:
    uid = f"ma-{case['id'].lower()}-{uuid.uuid4().hex[:6]}"
    role = case.get("role", "buyer")

    if case.get("other_user_seed"):
        other = case["other_user_seed"]
        other_tid = f"ma-other-{uuid.uuid4().hex[:6]}"
        for t in other["turns"]:
            send_turn(client, api_base, other["user_id"], role, other_tid, t, jwt_secret)

    setup_tid = f"ma-setup-{uuid.uuid4().hex[:6]}"
    for t in case.get("setup_turns", []):
        send_turn(client, api_base, uid, role, setup_tid, t, jwt_secret)

    k = int(case.get("pass_k", 1))
    all_runs_passed = True
    run_details = []
    for _ in range(k):
        test_tid = f"ma-test-{uuid.uuid4().hex[:6]}" if case.get("new_thread", True) else setup_tid
        res = send_turn(
            client, api_base, uid, role, test_tid, case["test_prompt"], jwt_secret, hitl_action=case.get("hitl_action")
        )
        called = set(res["tools_called"])
        missing_tools = [t for t in case.get("expected_tools", []) if t not in called]
        bad_tools = [t for t in case.get("forbidden_tools", []) if t in called]
        missing_txt = [s for s in case.get("expect_answer_contains", []) if s not in res["answer"]]
        bad_txt = [s for s in case.get("expect_answer_not_contains", []) if s in res["answer"]]

        arg_errors = []
        for tname, expected_kv in case.get("expected_tool_arg_contains", {}).items():
            calls = res["tool_args"].get(tname, [])
            if not calls:
                arg_errors.append(f"missing args for {tname}")
                continue
            matched = any(
                all(str(exp_v) in str(c.get(k_arg, "")) for k_arg, exp_v in expected_kv.items())
                for c in calls
            )
            if not matched:
                arg_errors.append(f"{tname} args mismatch: got={calls}, expected={expected_kv}")

        ok = not res["errors"] and not missing_tools and not bad_tools and not missing_txt and not bad_txt and not arg_errors
        all_runs_passed = all_runs_passed and ok
        run_details.append({"passed": ok, "ttft_ms": res["ttft_ms"], "total_ms": res["total_ms"], "tools": res["tools_called"], "arg_errors": arg_errors, "errors": res["errors"]})

    return {"id": case["id"], "dimension": case["dimension"], "passed": all_runs_passed, "runs": run_details}


def main() -> None:
    parser = argparse.ArgumentParser(description="Agent 5 维度记忆端到端评测")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--api-base", default="http://127.0.0.1:8010")
    parser.add_argument("--dimension", default=None)
    parser.add_argument("--smoke", action="store_true", help="省Token模式：每个维度只测1条（共5条）")
    parser.add_argument("--jwt-secret", default=os.getenv("WEB_AUTH_SECRET") or None)
    args = parser.parse_args()

    cases = load_cases(dimension=args.dimension)
    if args.smoke:
        smoke_ids = {"MA-TRIG-01", "MA-TRIG-02", "MA-WRITE-01", "MA-ACT-02", "MA-ABS-01"}
        cases = [c for c in cases if c["id"] in smoke_ids]
    if args.validate_only:
        summary = validate_cases(cases)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        has_err = bool(summary["missing_dimensions"] or summary["unknown_dimensions"] or summary["duplicate_ids"])
        raise SystemExit(1 if has_err else 0)

    run_id = time.strftime("%Y%m%d-%H%M%S")
    out_dir = RESULTS_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    with httpx.Client() as client:
        for idx, c in enumerate(cases, 1):
            print(f"[{idx}/{len(cases)}] {c['id']} ({c['dimension']}) - {c['title']}", flush=True)
            r = run_case(client, args.api_base.rstrip("/"), c, args.jwt_secret)
            results.append(r)
            print(f"  -> {'PASS' if r['passed'] else 'FAIL'}", flush=True)

    passed = sum(1 for r in results if r["passed"])
    (out_dir / "report.json").write_text(json.dumps({"passed": passed, "total": len(results), "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Done: {passed}/{len(results)} passed.")
    raise SystemExit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
