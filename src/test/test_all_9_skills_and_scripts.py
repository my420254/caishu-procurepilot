"""TDD suite for Issue 03: All 9 builtin skills, offline sandbox scripts,
26-chart reference alignment, HITL camelCase/snake_case normalization, and subagent YAML contracts.
"""
from __future__ import annotations

import json
import re
import subprocess
import uuid
from pathlib import Path

import pytest
import yaml

from src.agent.backends.custom_opensandbox import CustomOpenSandbox
from src.agent.progressive_skills import SkillCatalog
from src.agent.tools.chart_generator import CHART_TYPES
from src.agent.tools.hitl_tools import parse_supplement_text, validate_order_data


ALL_9_SKILL_IDS = {
    "builtin/main/skill-management/SKILL.md",
    "builtin/procurement/inventory-optimizer/SKILL.md",
    "builtin/procurement/price-comparison/SKILL.md",
    "builtin/procurement/procurement-analysis/SKILL.md",
    "builtin/procurement/report-generator/SKILL.md",
    "builtin/procurement/supplier-analysis/SKILL.md",
    "builtin/procurement/supplier-price-urls/SKILL.md",
    "builtin/procurement/web-content-fetcher/SKILL.md",
    "builtin/procurement/web-scraper/SKILL.md",
}


@pytest.fixture(scope="module")
def offline_skill_sandbox():
    name = f"erp-sandbox-skill-test-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        [
            "docker", "run", "-d", "--rm",
            "--name", name,
            "--network", "none",
            "-w", "/workspace",
            "erp-sandbox:latest",
            "sleep", "600",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    sbx = CustomOpenSandbox(container_name=name, work_dir="/workspace", timeout=60)
    try:
        yield sbx
    finally:
        sbx.destroy_container()


def test_c_skill_9_all_catalog_and_reference_alignment():
    """C-SKILL-9-ALL: All 9 builtin skills load cleanly, chart_params.md matches 26 CHART_TYPES, and zero example.com links."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    catalog = SkillCatalog(root=repo_root / "src/skills", user_id="test_skill_user", allowed_builtin_skills=None)
    list_tool, read_tool, res_tool = catalog.tools()

    listing = list_tool.invoke({"query": "", "limit": 20})
    for sid in ALL_9_SKILL_IDS:
        assert sid in listing, f"Missing skill in catalog: {sid}"
        body = read_tool.invoke({"skill_id": sid})
        assert "https://example.com" not in body, f"Stale example.com URL found in {sid}"
        assert "错误:" not in body[:30], f"Failed to read {sid}: {body}"

    # Verify supplier-price-urls aligns with real erp-go precision suppliers
    sup_body = read_tool.invoke({"skill_id": "builtin/procurement/supplier-price-urls/SKILL.md"})
    assert "绿的谐波" in sup_body and "汇川技术" in sup_body

    # Verify chart_params.md matches exact 26 CHART_TYPES and has no bogus `filename` param
    chart_ref_raw = res_tool.invoke({
        "skill_id": "builtin/procurement/procurement-analysis/SKILL.md",
        "path": "references/chart_params.md",
    })
    chart_ref_obj = json.loads(chart_ref_raw)
    assert chart_ref_obj.get("success") is True
    chart_ref = chart_ref_obj["content"]
    assert "filename:" not in chart_ref
    assert "/output/" not in chart_ref
    documented_types = set(re.findall(r"^\|\s*`([a-z_]+)`\s*\|", chart_ref, re.MULTILINE))
    assert documented_types == set(CHART_TYPES), (
        f"Mismatch with CHART_TYPES. Missing: {set(CHART_TYPES) - documented_types}, "
        f"Extra: {documented_types - set(CHART_TYPES)}"
    )


def test_c_skill_9_offline_scripts_run_in_network_none_sandbox(offline_skill_sandbox):
    """C-SKILL-9-ALL: fetcher.py, scraper.py, and download_skill.py must work offline without pip install."""
    sbx = offline_skill_sandbox
    repo_root = Path(__file__).resolve().parent.parent.parent

    # Upload 3 scripts into sandbox /workspace/test_scripts/
    fetcher_src = (repo_root / "src/skills/procurement/web-content-fetcher/fetcher.py").read_text(encoding="utf-8")
    scraper_src = (repo_root / "src/skills/procurement/web-scraper/scraper.py").read_text(encoding="utf-8")
    dl_skill_src = (repo_root / "src/skills/main/skill-management/download_skill.py").read_text(encoding="utf-8")

    sbx.write_file("/workspace/test_scripts/fetcher.py", fetcher_src)
    sbx.write_file("/workspace/test_scripts/scraper.py", scraper_src)
    sbx.write_file("/workspace/test_scripts/download_skill.py", dl_skill_src)

    sample_html = """
    <html>
      <head><title>绿的谐波报价单</title><script>alert(1)</script></head>
      <body>
        <main>
          <h1>CSF系列谐波减速机报价</h1>
          <p>标准交期 7 天，含税价如下：</p>
          <table>
            <tr><th>型号</th><th>单价</th></tr>
            <tr><td>CSF-17-80</td><td>2680</td></tr>
          </table>
          <a href="https://example.org/quote">查看详情</a>
        </main>
      </body>
    </html>
    """
    sbx.write_file("/workspace/test_scripts/sample.html", sample_html)

    # 1) fetcher.py --input -> Markdown
    r_fetch = sbx.execute(
        "python3 /workspace/test_scripts/fetcher.py --input /workspace/test_scripts/sample.html "
        "--output /workspace/test_scripts/out.md"
    )
    assert r_fetch.exit_code == 0, f"fetcher.py failed: {r_fetch.output}"
    md_out = sbx.read_file("/workspace/test_scripts/out.md")
    assert "CSF系列谐波减速机报价" in md_out
    assert "CSF-17-80" in md_out
    assert "alert(1)" not in md_out

    # 2) scraper.py --input -> JSON
    r_scrape = sbx.execute(
        "python3 /workspace/test_scripts/scraper.py --input /workspace/test_scripts/sample.html "
        "--output /workspace/test_scripts/out.json"
    )
    assert r_scrape.exit_code == 0, f"scraper.py failed: {r_scrape.output}"
    scraped = json.loads(sbx.read_file("/workspace/test_scripts/out.json"))
    assert scraped["title"] == "绿的谐波报价单"
    assert scraped["tables"] == [[["型号", "单价"], ["CSF-17-80", "2680"]]]

    # 3) download_skill.py --validate-dir (valid vs invalid)
    sbx.write_file(
        "/workspace/test_scripts/good_skill/SKILL.md",
        "---\nname: good-demo\ndescription: demo\nscope: procurement\n---\n# Body\n",
    )
    r_ok = sbx.execute("python3 /workspace/test_scripts/download_skill.py --validate-dir /workspace/test_scripts/good_skill")
    assert r_ok.exit_code == 0, f"download_skill.py failed on valid skill: {r_ok.output}"

    sbx.write_file("/workspace/test_scripts/bad_skill/SKILL.md", "# Missing frontmatter\n")
    r_bad = sbx.execute("python3 /workspace/test_scripts/download_skill.py --validate-dir /workspace/test_scripts/bad_skill")
    assert r_bad.exit_code != 0


def test_c_hitl_norm_01_snake_case_and_camel_case_and_subagents():
    """C-HITL-NORM-01: hitl_tools supports both snake_case and camelCase, and subagent YAMLs include export tools."""
    # Snake_case complete payload should have zero missing fields
    snake_complete = {
        "order_number": "PO-202611-099",
        "items": [{"part_id": 1, "quantity": 5, "unit_price": 2680.0}],
    }
    assert validate_order_data(snake_complete) == []

    # Partial snake_case + natural language supplement
    partial = {"order_number": "PO-202611-100", "items": [{"part_id": 1}]}
    missing = validate_order_data(partial)
    assert any("quantity" in m for m in missing)
    assert any("unitPrice" in m or "unit_price" in m for m in missing)

    merged = parse_supplement_text("数量 10 单价 2680", partial)
    assert validate_order_data(merged) == []

    # Subagent YAMLs check
    repo_root = Path(__file__).resolve().parent.parent.parent
    analyst = yaml.safe_load((repo_root / "src/agent/subagents/configs/procurement_analyst.yaml").read_text(encoding="utf-8"))
    order_sa = yaml.safe_load((repo_root / "src/agent/subagents/configs/procurement_order.yaml").read_text(encoding="utf-8"))

    for req_tool in ("download_sandbox_file", "list_sandbox_files", "generate_document", "generate_table_report"):
        assert req_tool in analyst["tools"], f"procurement-analyst missing {req_tool}"
    assert "试验台公开备件" not in analyst["system_prompt"]
    assert "试验台公开备件" not in order_sa["system_prompt"]
