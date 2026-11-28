"""全场景端到端黄金评测与覆盖率校验器。

支持两种模式：
1. `--validate-only`（零大模型费用）：
   - 校验 `full_coverage_cases.jsonl` 格式与唯一性；
   - 动态扫描 FastMCP 23 个工具 + Agent 12 个自定义工具 + 9 个内置 Skill + 4 类角色，验证 100% 覆盖；
   - 连接 PostgreSQL (`erp_sim`) 核验用例引用的零件、供应商、订单与库位真实存在。
2. 在线端到端跑批（需 API Token 额度）：
   - 通过 `/api/chat/stream` + `/api/chat/{thread_id}/resume` 跑真大模型对话；
   - 校验实际调用的工具、禁止触发的工具、关键词命中、HITL 恢复与沙箱下载链接可达性；
   - 输出 `results/<run_id>/report.json` 与 `report.md`。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import psycopg
from dotenv import load_dotenv
from fastmcp import FastMCP

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CASES_PATH = Path(__file__).parent / "full_coverage_cases.jsonl"
RESULTS_DIR = Path(__file__).parent / "results"
DEFAULT_DSN = os.getenv("POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/erp")
ROLES = {"buyer", "approver", "warehouse", "admin"}
BUILTIN_SANDBOX_TOOLS = {"execute", "write_file", "read_file", "edit_file", "ls", "glob", "grep"}


def load_cases(suite: str | None = None, case_id: str | None = None) -> list[dict[str, Any]]:
    cases = [
        json.loads(line)
        for line in CASES_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if suite:
        cases = [c for c in cases if c.get("suite") == suite]
    if case_id:
        cases = [c for c in cases if c.get("id") == case_id]
    return cases


async def discover_capabilities() -> dict[str, set[str]]:
    from src.agent.tools.chart_generator import generate_chart
    from src.agent.tools.document_generator import generate_document, generate_table_report
    from src.agent.tools.download_sandbox_file import download_sandbox_file, list_sandbox_files
    from src.agent.tools.hitl_tools import request_order_info
    from src.agent.tools.memory_tools import read_memory, remember
    from src.agent.tools.skill_management import list_user_skills
    from src.agent.tools.web_fetch import install_skill, web_fetch
    from src.agent.tools.web_search import web_search
    from src.agent.progressive_skills import SkillCatalog
    from src.mcp_server.tools.inventory_tools import register_inventory_tools
    from src.mcp_server.tools.order_tools import register_order_tools
    from src.mcp_server.tools.parts_tools import register_parts_tools
    from src.mcp_server.tools.suppliers_tools import register_supplier_tools

    mcp = FastMCP("golden-e2e-discovery")
    register_parts_tools(mcp)
    register_inventory_tools(mcp)
    register_supplier_tools(mcp)
    register_order_tools(mcp)
    mcp_tools = {t.name for t in await mcp.list_tools()}

    custom_tools = {
        generate_chart.name,
        generate_document.name,
        generate_table_report.name,
        download_sandbox_file.name,
        list_sandbox_files.name,
        read_memory.name,
        remember.name,
        list_user_skills.name,
        web_search.name,
        web_fetch.name,
        install_skill.name,
        request_order_info.name,
    }

    skill_catalog = SkillCatalog(ROOT / "src" / "skills", user_id="golden_eval")
    skill_tools = {t.name for t in skill_catalog.tools()}
    custom_tools.update(skill_tools)

    skills_dir = ROOT / "src" / "skills"
    skills = {p.parent.name for p in skills_dir.rglob("SKILL.md")}

    return {
        "mcp_tools": mcp_tools,
        "custom_tools": custom_tools,
        "all_tools": mcp_tools | custom_tools,
        "skills": skills,
    }


def validate_cases_and_coverage(cases: list[dict[str, Any]], dsn: str) -> dict[str, Any]:
    caps = asyncio.run(discover_capabilities())

    ids = [c["id"] for c in cases]
    dup_ids = {i for i in ids if ids.count(i) > 1}
    if dup_ids:
        raise SystemExit(f"Duplicate case IDs: {sorted(dup_ids)}")

    covered_tools: set[str] = set()
    covered_skills: set[str] = set()
    covered_roles: set[str] = set()
    for c in cases:
        covered_tools.update(c.get("expected_tools", []))
        covered_skills.update(c.get("expected_skills", []))
        if c.get("role"):
            covered_roles.add(c["role"])

    missing_tools = sorted(caps["all_tools"] - covered_tools)
    unknown_tools = sorted(covered_tools - caps["all_tools"] - BUILTIN_SANDBOX_TOOLS)
    missing_skills = sorted(caps["skills"] - covered_skills)
    unknown_skills = sorted(covered_skills - caps["skills"])
    missing_roles = sorted(ROLES - covered_roles)

    # Verify DB references exist in erp_sim
    missing_refs: list[str] = []
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT part_code FROM erp_sim.parts")
            db_parts = {r[0] for r in cur.fetchall()}
            cur.execute("SELECT supplier_code FROM erp_sim.suppliers")
            db_suppliers = {r[0] for r in cur.fetchall()}
            cur.execute("SELECT order_number FROM erp_sim.orders")
            db_orders = {r[0] for r in cur.fetchall()}
            cur.execute("SELECT DISTINCT warehouse_location FROM erp_sim.inventories")
            db_locs = {r[0] for r in cur.fetchall()}

    for c in cases:
        refs = c.get("verify_db_refs", {})
        for code in refs.get("part_codes", []):
            if code not in db_parts:
                missing_refs.append(f"{c['id']}: missing part_code={code}")
        for code in refs.get("supplier_codes", []):
            if code not in db_suppliers:
                missing_refs.append(f"{c['id']}: missing supplier_code={code}")
        for ono in refs.get("order_numbers", []):
            if ono not in db_orders:
                missing_refs.append(f"{c['id']}: missing order_number={ono}")
        for loc in refs.get("warehouse_locations", []):
            if loc not in db_locs:
                missing_refs.append(f"{c['id']}: missing warehouse_location={loc}")

    summary = {
        "total_cases": len(cases),
        "mcp_tools_total": len(caps["mcp_tools"]),
        "custom_tools_total": len(caps["custom_tools"]),
        "all_tools_covered": len(caps["all_tools"] & covered_tools),
        "all_tools_total": len(caps["all_tools"]),
        "skills_covered": len(caps["skills"] & covered_skills),
        "skills_total": len(caps["skills"]),
        "roles_covered": sorted(covered_roles),
        "missing_tools": missing_tools,
        "unknown_tools": unknown_tools,
        "missing_skills": missing_skills,
        "unknown_skills": unknown_skills,
        "missing_roles": missing_roles,
        "missing_db_refs": missing_refs,
    }
    return summary


def mint_hs256_jwt(secret: str, user_id: str, username: str, role: str) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=")
    now = int(time.time())
    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": user_id, "username": username, "role": role, "iat": now, "exp": now + 3600}).encode()
    ).rstrip(b"=")
    signing_input = header + b"." + payload
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()).rstrip(b"=")
    return f"{signing_input.decode()}.{sig.decode()}"


def parse_sse_stream(resp: httpx.Response, started_at: float) -> dict[str, Any]:
    event_name = ""
    last_tool = ""
    tools_called: list[str] = []
    skills_read: list[str] = []
    tokens: list[str] = []
    interrupts: list[dict[str, Any]] = []
    errors: list[str] = []
    interrupted = False
    first_event_ms: float | None = None
    ttft_ms: float | None = None

    for raw_line in resp.iter_lines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
            if first_event_ms is None:
                first_event_ms = round((time.perf_counter() - started_at) * 1000.0, 1)
        elif line.startswith("data:"):
            payload = json.loads(line[5:].strip())
            if event_name == "tool_start":
                name = payload.get("tool") or payload.get("name") or ""
                last_tool = name
                if name:
                    tools_called.append(name)
            elif event_name == "tool_args" and last_tool in {"read_skill", "read_skill_resource"}:
                args = payload.get("args") or {}
                if isinstance(args, dict):
                    sid = str(args.get("skill_id") or args.get("name") or "").strip()
                    if sid:
                        skills_read.append(sid.split("/")[-1])
            elif event_name == "token":
                content = payload.get("content", "")
                if content and ttft_ms is None:
                    ttft_ms = round((time.perf_counter() - started_at) * 1000.0, 1)
                tokens.append(content)
            elif event_name == "interrupt":
                interrupts.append(payload)
                interrupted = True
            elif event_name == "error":
                errors.append(payload.get("message", str(payload)))
            elif event_name == "done":
                interrupted = bool(payload.get("interrupted", interrupted))
    return {
        "tools_called": tools_called,
        "skills_read": skills_read,
        "answer": "".join(tokens),
        "interrupts": interrupts,
        "interrupted": interrupted,
        "errors": errors,
        "first_event_ms": first_event_ms,
        "ttft_ms": ttft_ms,
    }


def _render_run_token(text: str, run_token: str) -> str:
    return text.replace("{{RUN_ID}}", run_token)


def run_live_case(
    client: httpx.Client,
    api_base: str,
    case: dict[str, Any],
    jwt_secret: str | None,
    timeout: float,
    run_token: str,
) -> dict[str, Any]:
    started = time.perf_counter()
    role = case.get("role", "buyer")
    user_id = f"e2e-{role}"
    thread_id = f"e2e-{case['id'].lower()}-{uuid.uuid4().hex[:8]}"
    headers = {"Content-Type": "application/json"}
    if jwt_secret:
        headers["Authorization"] = f"Bearer {mint_hs256_jwt(jwt_secret, user_id, user_id, role)}"

    prompt = _render_run_token(case["prompt"], run_token)
    expected_texts = [_render_run_token(s, run_token) for s in case.get("expect_answer_contains", [])]

    all_tools: list[str] = []
    all_skills: list[str] = []
    all_answers: list[str] = []
    all_errors: list[str] = []

    t0 = time.perf_counter()
    with client.stream(
        "POST",
        f"{api_base}/api/chat/stream",
        json={"message": prompt, "thread_id": thread_id, "user_id": user_id, "username": user_id},
        headers=headers,
        timeout=timeout,
    ) as resp:
        resp.raise_for_status()
        res = parse_sse_stream(resp, t0)

    all_tools.extend(res["tools_called"])
    all_skills.extend(res["skills_read"])
    all_answers.append(res["answer"])
    all_errors.extend(res["errors"])

    if res["interrupted"] and case.get("hitl_action"):
        resume_payload = {"resume": {"decisions": [{"type": case["hitl_action"]}]}}
        t_res = time.perf_counter()
        with client.stream(
            "POST",
            f"{api_base}/api/chat/{thread_id}/resume",
            json=resume_payload,
            headers=headers,
            timeout=timeout,
        ) as resp2:
            resp2.raise_for_status()
            res2 = parse_sse_stream(resp2, t_res)
        all_tools.extend(res2["tools_called"])
        all_skills.extend(res2["skills_read"])
        all_answers.append(res2["answer"])
        all_errors.extend(res2["errors"])

    full_answer = "\n".join(all_answers)
    called_set = set(all_tools)
    skills_set = set(all_skills)
    missing_expected = [t for t in case.get("expected_tools", []) if t not in called_set]
    missing_skills = [s for s in case.get("expected_skills", []) if s not in skills_set]
    hit_forbidden = [t for t in case.get("forbidden_tools", []) if t in called_set]
    normalized_answer = full_answer.replace(",", "")
    missing_text = [s for s in expected_texts if s not in full_answer and s not in normalized_answer]
    bad_text = [s for s in case.get("expect_answer_not_contains", []) if s in full_answer]

    download_ok = True
    download_urls = re.findall(r"/api/download/[^\s)\"'>`]+", full_answer)
    if case.get("expect_download"):
        if not download_urls:
            download_ok = False
        else:
            for u in download_urls:
                dl = client.get(f"{api_base}{u}", headers=headers, timeout=30)
                if dl.status_code != 200 or len(dl.content) == 0:
                    download_ok = False

    passed = (
        not all_errors
        and not missing_expected
        and not missing_skills
        and not hit_forbidden
        and not missing_text
        and not bad_text
        and download_ok
    )
    return {
        "id": case["id"],
        "suite": case["suite"],
        "role": role,
        "title": case["title"],
        "passed": passed,
        "seconds": round(time.perf_counter() - started, 2),
        "first_event_ms": res["first_event_ms"],
        "ttft_ms": res["ttft_ms"],
        "tools_called": all_tools,
        "skills_read": all_skills,
        "missing_expected_tools": missing_expected,
        "missing_expected_skills": missing_skills,
        "hit_forbidden_tools": hit_forbidden,
        "missing_text": missing_text,
        "bad_text": bad_text,
        "download_ok": download_ok,
        "download_urls": download_urls,
        "errors": all_errors,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="ERP-AGENT 全覆盖端到端黄金评测")
    parser.add_argument("--validate-only", action="store_true", help="离线校验覆盖率与DB引用（零大模型费用）")
    parser.add_argument("--api-base", default="http://127.0.0.1:8010", help="FastAPI 服务地址")
    parser.add_argument("--suite", default=None, help="只运行指定 suite")
    parser.add_argument("--case", default=None, help="只运行指定 case id")
    parser.add_argument("--smoke", action="store_true", help="省Token冒烟模式：只跑6条核心代表用例")
    parser.add_argument("--fail-fast", action="store_true", help="遇到失败立即中止")
    parser.add_argument("--jwt-secret", default=os.getenv("WEB_AUTH_SECRET") or None, help="启用JWT鉴权时按角色签发Token")
    parser.add_argument("--timeout", type=float, default=180.0, help="单条SSE超时秒数")
    args = parser.parse_args()

    cases = load_cases(suite=args.suite, case_id=args.case)
    if args.smoke:
        smoke_ids = {"E2E-PART-01", "E2E-SBX-01", "E2E-SBX-06", "E2E-MEM-07", "E2E-SEC-01", "E2E-SEC-03"}
        cases = [c for c in cases if c["id"] in smoke_ids]
    if args.validate_only:
        summary = validate_cases_and_coverage(cases, DEFAULT_DSN)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        has_gap = any([
            summary["missing_tools"],
            summary["unknown_tools"],
            summary["missing_skills"],
            summary["unknown_skills"],
            summary["missing_roles"],
            summary["missing_db_refs"],
        ])
        raise SystemExit(1 if has_gap else 0)

    run_token = uuid.uuid4().hex[:6].upper()
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + run_token.lower()
    out_dir = RESULTS_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    with httpx.Client() as client:
        for idx, c in enumerate(cases, start=1):
            print(f"[{idx}/{len(cases)}] {c['id']} ({c['role']}) - {c['title']}", flush=True)
            res = run_live_case(client, args.api_base.rstrip("/"), c, args.jwt_secret, args.timeout, run_token)
            results.append(res)
            status = "PASS" if res["passed"] else "FAIL"
            print(f"  -> {status} (total={res['seconds']}s, ttft={res['ttft_ms']}ms) tools={res['tools_called']}", flush=True)
            if args.fail_fast and not res["passed"]:
                break

    ttfts = sorted(r["ttft_ms"] for r in results if r.get("ttft_ms") is not None)
    p50_ttft = ttfts[len(ttfts) // 2] if ttfts else None
    p95_ttft = ttfts[min(len(ttfts) - 1, int(len(ttfts) * 0.95))] if ttfts else None
    passed_count = sum(1 for r in results if r["passed"])
    report = {
        "run_id": run_id,
        "total": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "p50_ttft_ms": p50_ttft,
        "p95_ttft_ms": p95_ttft,
        "results": results,
    }
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Done: {passed_count}/{len(results)} passed | P50 TTFT={p50_ttft}ms | P95 TTFT={p95_ttft}ms. Report: {out_dir / 'report.json'}")
    raise SystemExit(0 if passed_count == len(results) else 1)


if __name__ == "__main__":
    main()
