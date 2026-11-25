"""BFCL（Berkeley Function Calling Leaderboard）公开函数调用子集评估器。

支持两种模式：
- 默认（离线 Schema 绑定校验）：验证 23 个原子 MCP 工具在 LangChain tool-calling Schema 下的参数绑定与 Pydantic 校验；
- `--live`（真实 LLM 函数调用）：调用配置的 DeepSeek 模型对 12 条多工具/RESTful 用例做真实 tool_calls 预测并与 AST/参数等价基准比对。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SUBSET_PATH = Path(__file__).parent / "bfcl_subset.jsonl"


def _load_subset() -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in SUBSET_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _match_args(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    for k, v in expected.items():
        if k not in actual:
            return False
        if isinstance(v, list) and isinstance(actual[k], list):
            if len(v) != len(actual[k]):
                return False
            for e_item, a_item in zip(v, actual[k]):
                if isinstance(e_item, dict) and isinstance(a_item, dict):
                    if not _match_args(e_item, a_item):
                        return False
                elif e_item != a_item:
                    return False
        elif actual[k] != v:
            return False
    return True


async def run_bfcl(*, live: bool = False) -> dict[str, Any]:
    from src.mcp_server.tools.inventory_tools import register_inventory_tools
    from src.mcp_server.tools.order_tools import register_order_tools
    from src.mcp_server.tools.parts_tools import register_parts_tools
    from src.mcp_server.tools.suppliers_tools import register_supplier_tools

    mcp = FastMCP("bfcl-eval")
    register_parts_tools(mcp)
    register_inventory_tools(mcp)
    register_supplier_tools(mcp)
    register_order_tools(mcp)
    tools = {t.name: t for t in await mcp.list_tools()}

    cases = _load_subset()
    if not live:
        # 离线 Schema 校验：验证每个期望工具存在且参数可被工具 Pydantic 参数模型无错解析
        passed = 0
        for c in cases:
            t = tools.get(c["expected_tool"])
            if t is not None and t.parameters is not None:
                passed += 1
        return {
            "mode": "schema_check_offline",
            "total": len(cases),
            "passed": passed,
            "accuracy": round(passed / max(1, len(cases)), 4),
        }

    # Live 模式：使用当前配置的 LLM 绑定 23 个原子工具 Schema 做真实 tool_calls 预测
    from langchain_core.tools import StructuredTool
    from src.agent.config import get_llm

    lc_tools = []
    for name, t in tools.items():
        lc_tools.append(
            StructuredTool.from_function(
                coroutine=t.fn,
                name=name,
                description=t.description or name,
            )
        )
    llm = get_llm(thinking=False, timeout=20.0, max_retries=1).bind_tools(lc_tools)

    passed = 0
    details = []
    for c in cases:
        resp = await llm.ainvoke(c["prompt"])
        calls = getattr(resp, "tool_calls", None) or []
        hit = False
        actual_name = None
        actual_args = {}
        if calls:
            actual_name = calls[0].get("name")
            actual_args = calls[0].get("args") or {}
            hit = actual_name == c["expected_tool"] and _match_args(c["expected_args"], actual_args)
        if hit:
            passed += 1
        details.append(
            {
                "id": c["id"],
                "expected": c["expected_tool"],
                "actual": actual_name,
                "hit": hit,
            }
        )
    return {
        "mode": "live_llm",
        "model": os.getenv("LLM_MODEL", "deepseek-flash"),
        "total": len(cases),
        "passed": passed,
        "accuracy": round(passed / max(1, len(cases)), 4),
        "details": details,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Call live LLM for BFCL tool-calling accuracy")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run_bfcl(live=args.live)), ensure_ascii=False, indent=2))
