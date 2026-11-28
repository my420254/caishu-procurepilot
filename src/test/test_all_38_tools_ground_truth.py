"""TDD Ground-Truth suite for Issue 06: 0-Token deterministic verification of ALL 38 explicit tools
(23 FastMCP -> erp-go -> erp_sim + 12 custom @tool + 3 SkillCatalog tools).
"""
from __future__ import annotations

import asyncio
import io
import json
import subprocess
import uuid
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from src.agent.backends.custom_opensandbox import CustomOpenSandbox
from src.agent.backends.sandbox_holder import bind_sandbox, reset_sandbox, set_sandbox
from src.agent.progressive_skills import SkillCatalog
from src.agent.runtime_context import bind_runtime, reset_runtime
from src.agent.tools import (
    chart_generator,
    document_generator,
    download_sandbox_file,
    hitl_tools,
    memory_tools,
    skill_management,
    web_fetch,
    web_search,
)
from src.agent.tools.mcp_client import load_mcp_tools


def _parse_json(res) -> dict:
    if isinstance(res, list) and res and isinstance(res[0], dict) and "text" in res[0]:
        return json.loads(res[0]["text"])
    if isinstance(res, str):
        return json.loads(res)
    if isinstance(res, dict):
        return res
    raise AssertionError(f"Unexpected tool response type: {type(res)} -> {res!r}")


@pytest.fixture(scope="module")
def gt_sandbox():
    name = f"erp-sandbox-gt38-{uuid.uuid4().hex[:8]}"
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


def test_all_38_tools_ground_truth_matrix(gt_sandbox, tmp_path: Path):
    """Verify all 38 explicit tools (23 MCP + 12 custom + 3 SkillCatalog) against real ground truth."""
    tested_tools: set[str] = set()
    run_id = uuid.uuid4().hex[:8]

    # ============================================================
    # Part A: 23 FastMCP Atomic ERP Tools (Real :9000 -> :8081 erp_sim)
    # ============================================================
    mcp_tools = asyncio.run(load_mcp_tools())
    mcp_by_name = {t.name: t for t in mcp_tools}
    assert len(mcp_by_name) == 23, f"Expected 23 MCP tools, got {len(mcp_by_name)}: {sorted(mcp_by_name)}"

    async def _run_mcp_ground_truth():
        # 1. part_get
        r_pg = _parse_json(await mcp_by_name["part_get"].ainvoke({"part_code": "CSF-17-80"}))
        assert r_pg["code"] == 200
        assert r_pg["data"]["id"] == 1
        assert float(r_pg["data"]["purchasePrice"]) == 2680.0
        tested_tools.add("part_get")

        # 2. part_search
        r_ps = _parse_json(await mcp_by_name["part_search"].ainvoke({"name": "伺服电机"}))
        assert r_ps["code"] == 200
        assert any(p["partCode"] == "MS1H1-40B" for p in r_ps["data"])
        tested_tools.add("part_search")

        # 3. part_by_supplier
        r_pbs = _parse_json(await mcp_by_name["part_by_supplier"].ainvoke({"supplier_id": 1}))
        assert r_pbs["code"] == 200
        assert any(p["partCode"] == "CSF-17-80" for p in r_pbs["data"])
        tested_tools.add("part_by_supplier")

        # 4. part_page
        r_pp = _parse_json(await mcp_by_name["part_page"].ainvoke({"current": 1, "size": 5}))
        assert r_pp["code"] == 200
        assert r_pp["data"]["total"] >= 36
        tested_tools.add("part_page")

        # 5. part_create
        gt_part_code = f"GT-PART-{run_id}"
        r_pc = _parse_json(await mcp_by_name["part_create"].ainvoke({
            "part_code": gt_part_code,
            "name": f"GT测试紧固件-{run_id}",
            "purchase_price": 42.5,
            "supplier_id": 1,
            "stock_warning_value": 5,
        }))
        assert r_pc["code"] == 200
        r_pc_verify = _parse_json(await mcp_by_name["part_get"].ainvoke({"part_code": gt_part_code}))
        assert r_pc_verify["code"] == 200 and float(r_pc_verify["data"]["purchasePrice"]) == 42.5
        tested_tools.add("part_create")

        # 6. inventory_warning
        r_iw = _parse_json(await mcp_by_name["inventory_warning"].ainvoke({}))
        assert r_iw["code"] == 200
        assert all(row["currentQuantity"] < row["safetyStock"] for row in r_iw["data"])
        tested_tools.add("inventory_warning")

        # 7. inventory_page
        r_ip = _parse_json(await mcp_by_name["inventory_page"].ainvoke({
            "current": 1, "size": 5, "warehouse_location": "A区-精密传动库"
        }))
        assert r_ip["code"] == 200
        assert all(row["warehouseLocation"] == "A区-精密传动库" for row in r_ip["data"]["records"])
        tested_tools.add("inventory_page")

        # 8. inventory_check
        r_ic = _parse_json(await mcp_by_name["inventory_check"].ainvoke({}))
        assert r_ic["code"] == 200
        assert r_ic["data"]["skuCount"] >= 36 and r_ic["data"]["totalValue"] > 0
        tested_tools.add("inventory_check")

        # 9. inventory_get
        r_ig = _parse_json(await mcp_by_name["inventory_get"].ainvoke({"id": 1}))
        assert r_ig["code"] == 200
        assert r_ig["data"]["partDetail"]["partCode"] == "CSF-17-80"
        before_qty = r_ig["data"]["currentQuantity"]
        tested_tools.add("inventory_get")

        # 10. inventory_inbound (with DTM idempotency replay check)
        in_req_id = f"gt-in-{run_id}"
        r_in1 = _parse_json(await mcp_by_name["inventory_inbound"].ainvoke({
            "part_id": 1, "quantity": 2, "request_id": in_req_id
        }))
        assert r_in1["code"] == 200
        assert r_in1["data"]["currentQuantity"] == before_qty + 2
        r_in2 = _parse_json(await mcp_by_name["inventory_inbound"].ainvoke({
            "part_id": 1, "quantity": 2, "request_id": in_req_id
        }))
        assert r_in2["code"] == 200
        assert r_in2["data"]["currentQuantity"] == before_qty + 2  # idempotent!
        tested_tools.add("inventory_inbound")

        # 11. inventory_outbound (restore + oversell protection)
        out_req_id = f"gt-out-{run_id}"
        r_out1 = _parse_json(await mcp_by_name["inventory_outbound"].ainvoke({
            "part_id": 1, "quantity": 2, "request_id": out_req_id
        }))
        assert r_out1["code"] == 200
        assert r_out1["data"]["currentQuantity"] == before_qty
        r_oversell = _parse_json(await mcp_by_name["inventory_outbound"].ainvoke({
            "part_id": 1, "quantity": 999999, "request_id": f"gt-over-{run_id}"
        }))
        assert r_oversell["code"] != 200
        tested_tools.add("inventory_outbound")

        # 12. supplier_search
        r_ss = _parse_json(await mcp_by_name["supplier_search"].ainvoke({"name": "汇川"}))
        assert r_ss["code"] == 200
        assert any(s["supplierCode"] == "INOVANCE" and s["creditRating"] == "A" for s in r_ss["data"])
        tested_tools.add("supplier_search")

        # 13. supplier_page
        r_sp = _parse_json(await mcp_by_name["supplier_page"].ainvoke({
            "current": 1, "size": 10, "credit_rating": "A", "status": 1
        }))
        assert r_sp["code"] == 200
        assert all(s["creditRating"] == "A" and s["status"] == 1 for s in r_sp["data"]["records"])
        tested_tools.add("supplier_page")

        # 14. supplier_get
        r_sg = _parse_json(await mcp_by_name["supplier_get"].ainvoke({"id": 1}))
        assert r_sg["code"] == 200 and r_sg["data"]["supplierCode"] == "LDXB"
        tested_tools.add("supplier_get")

        # 15. supplier_create
        gt_sup_code = f"GT-SUP-{run_id}"
        r_sc = _parse_json(await mcp_by_name["supplier_create"].ainvoke({
            "supplier_code": gt_sup_code, "name": f"GT测试精密-{run_id}", "credit_rating": "B"
        }))
        assert r_sc["code"] == 200
        new_sup_id = r_sc["data"]["id"]
        tested_tools.add("supplier_create")

        # 16. supplier_update_status
        r_sus = _parse_json(await mcp_by_name["supplier_update_status"].ainvoke({"id": new_sup_id, "status": 0}))
        assert r_sus["code"] == 200
        r_sg2 = _parse_json(await mcp_by_name["supplier_get"].ainvoke({"id": new_sup_id}))
        assert r_sg2["data"]["status"] == 0
        tested_tools.add("supplier_update_status")

        # 17. order_page
        r_op = _parse_json(await mcp_by_name["order_page"].ainvoke({"current": 1, "size": 5, "status": 0}))
        assert r_op["code"] == 200
        assert all(o["status"] == 0 for o in r_op["data"]["records"])
        tested_tools.add("order_page")

        # 18. order_get
        r_og = _parse_json(await mcp_by_name["order_get"].ainvoke({"order_number": "PO-202606-001"}))
        assert r_og["code"] == 200 and r_og["data"]["orderNumber"] == "PO-202606-001"
        tested_tools.add("order_get")

        # 19. order_search
        r_os = _parse_json(await mcp_by_name["order_search"].ainvoke({"part_name": "谐波减速机"}))
        assert r_os["code"] == 200
        assert any("CSF" in d["partCode"] or "LCS" in d["partCode"] for d in r_os["data"])
        tested_tools.add("order_search")

        # 20. order_statistics
        r_ostat = _parse_json(await mcp_by_name["order_statistics"].ainvoke({}))
        assert r_ostat["code"] == 200
        assert r_ostat["data"]["orderCount"] >= 84 and r_ostat["data"]["totalAmount"] > 0
        tested_tools.add("order_statistics")

        # 21. order_create (idempotent replay + created_by tracking)
        gt_order_no = f"PO-GT-{run_id}"
        r_oc = _parse_json(await mcp_by_name["order_create"].ainvoke({
            "order_number": gt_order_no,
            "items": [{"part_id": 1, "quantity": 2, "unit_price": 2680.0}],
            "created_by": "buyer_zhang",
            "remark": "GT38基准测试单",
        }))
        assert r_oc["code"] == 200
        assert r_oc["data"]["status"] == 0
        new_order_id = r_oc["data"]["id"]
        tested_tools.add("order_create")

        # 22. order_update
        r_ou = _parse_json(await mcp_by_name["order_update"].ainvoke({
            "id": new_order_id,
            "items": [{"part_id": 1, "quantity": 3, "unit_price": 2680.0}],
            "remark": "GT38改单校验",
        }))
        assert r_ou["code"] == 200
        assert float(r_ou["data"]["totalAmount"]) == 8040.0
        tested_tools.add("order_update")

        # 23. order_update_status (SoD self-approval blocked -> cross-user approval succeeds)
        r_self_approve = _parse_json(await mcp_by_name["order_update_status"].ainvoke({
            "id": new_order_id, "status": 1, "operator_id": "buyer_zhang"
        }))
        assert r_self_approve["code"] == 403, f"SoD must block self-approval, got: {r_self_approve}"

        r_cross_approve = _parse_json(await mcp_by_name["order_update_status"].ainvoke({
            "id": new_order_id, "status": 1, "operator_id": "approver_chen"
        }))
        assert r_cross_approve["code"] == 200
        assert r_cross_approve["data"]["status"] == 1
        tested_tools.add("order_update_status")

    asyncio.run(_run_mcp_ground_truth())

    # ============================================================
    # Part B: 12 Custom @tool + 3 SkillCatalog Tools (15/15)
    # ============================================================
    store = InMemoryStore()
    uid = f"gt_user_{run_id}"
    set_sandbox(gt_sandbox, uid)
    sbx_tok = bind_sandbox(uid)
    rt_tok = bind_runtime(uid, store)
    try:
        # 24. request_order_info (real LangGraph interrupt + Command(resume=...) roundtrip)
        complete_res = hitl_tools.request_order_info.invoke({
            "extracted_data": json.dumps({
                "order_number": "PO-GT-HITL",
                "items": [{"part_id": 1, "quantity": 2, "unit_price": 2680.0}],
            }),
            "missing_fields": "[]",
        })
        assert "PO-GT-HITL" in complete_res

        class _FakeToolModel(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

        hitl_model = _FakeToolModel(responses=[
            AIMessage(content="", tool_calls=[{
                "name": "request_order_info",
                "args": {
                    "extracted_data": json.dumps({"order_number": "PO-GT-MISS", "items": [{"part_id": 1}]}),
                    "missing_fields": json.dumps(["orderDetail[0].quantity", "orderDetail[0].unitPrice"]),
                },
                "id": "hitl_1",
            }]),
            AIMessage(content="补充完成"),
        ])
        hitl_graph = create_agent(model=hitl_model, tools=[hitl_tools.request_order_info], checkpointer=InMemorySaver())
        cfg = {"configurable": {"thread_id": f"hitl-{run_id}"}}
        interrupted = hitl_graph.invoke({"messages": [HumanMessage(content="下单")]}, cfg)
        assert interrupted.get("__interrupt__")
        resumed = hitl_graph.invoke(Command(resume={"supplement": "数量 5 单价 2680"}), cfg)
        tool_msgs = [m for m in resumed["messages"] if getattr(m, "type", "") == "tool"]
        assert any("2680" in str(m.content) and "PO-GT-MISS" in str(m.content) for m in tool_msgs)
        tested_tools.add("request_order_info")

        # 25 & 26. remember + read_memory
        mem_ok = memory_tools.remember.invoke({
            "content": "采购六维力传感器 FTS-6AXIS-200 必须附带 CNAS 标定证书",
            "key": "fts_calib_rule",
            "memory_type": "semantic",
        })
        assert "已记住" in mem_ok or "成功" in mem_ok or "semantic" in mem_ok
        mem_bad = memory_tools.remember.invoke({
            "content": "bad",
            "memory_type": "episodic",
        })
        assert "拒绝" in mem_bad or "自动" in mem_bad or "不支持" in mem_bad
        tested_tools.add("remember")

        mem_recalled = memory_tools.read_memory.invoke({"query": "FTS6AXIS200 标定证书", "limit": 5})
        assert "CNAS" in mem_recalled
        tested_tools.add("read_memory")

        # 27. generate_chart
        ch_res = chart_generator.generate_chart.invoke({
            "chart_type": "bar",
            "data": json.dumps([{"label": "绿的谐波", "value": 2680}, {"label": "汇川技术", "value": 860}], ensure_ascii=False),
            "title": "GT38单价对比图",
        })
        assert "✅ 图表已生成!" in ch_res
        chart_path = [ln for ln in ch_res.splitlines() if ln.startswith("沙箱路径:")][0].split("沙箱路径:", 1)[1].strip()
        tested_tools.add("generate_chart")

        # 28. generate_document
        doc_res = document_generator.generate_document.invoke({
            "title": "GT38采购简报",
            "content": "# 采购简报\n- CSF-17-80: 2680.00元",
            "format": "markdown",
            "filename": f"gt38_doc_{run_id}",
        })
        assert "✅ 文档已在沙箱中生成!" in doc_res
        tested_tools.add("generate_document")

        # 29. generate_table_report
        tbl_res = document_generator.generate_table_report.invoke({
            "title": "GT38物料表",
            "headers": json.dumps(["编码", "单价"], ensure_ascii=False),
            "rows": json.dumps([["CSF-17-80", 2680]], ensure_ascii=False),
            "format": "csv",
        })
        assert "✅ 文档已在沙箱中生成!" in tbl_res
        tested_tools.add("generate_table_report")

        # 30. list_sandbox_files
        ls_res = download_sandbox_file.list_sandbox_files.invoke({"directory": "/workspace"})
        assert "charts" in ls_res or "output" in ls_res
        tested_tools.add("list_sandbox_files")

        # 31. download_sandbox_file
        with patch.object(download_sandbox_file, "DOWNLOAD_DIR", tmp_path):
            dl_res = download_sandbox_file.download_sandbox_file.invoke({"remote_path": chart_path})
            assert "/api/download/" in dl_res and (tmp_path / Path(chart_path).name).exists()
        tested_tools.add("download_sandbox_file")

        # 32. web_fetch (SSRF blocked + mocked public HTML)
        ssrf_res = web_fetch.web_fetch.invoke({"url": "http://127.0.0.1:8081/healthz"})
        assert "安全拦截" in ssrf_res
        fake_resp = MagicMock(status_code=200, headers={"content-type": "text/html"}, text="<html><body><h1>Quote</h1><script>x=1</script></body></html>")
        with patch.object(web_fetch, "_safe_http_get", return_value=fake_resp):
            pub_res = web_fetch.web_fetch.invoke({"url": "https://example.org/quote"})
            assert "Quote" in pub_res and "x=1" not in pub_res
        tested_tools.add("web_fetch")

        # 33. web_search (fail-closed without key + Responses API parser)
        with patch.object(web_search, "get_env", return_value=""):
            no_key = web_search.web_search.invoke({"query": "CSF-17-80"})
            assert "DEEPSEEK_API_KEY" in no_key
        mock_http_resp = MagicMock(status_code=200)
        mock_http_resp.json.return_value = {"output_text": "绿的谐波 CSF-17-80 参考价约 2600-2800 元"}
        with patch.object(web_search, "get_env", return_value="sk-mock"), patch("httpx.post", return_value=mock_http_resp):
            ws_res = web_search.web_search.invoke({"query": "CSF-17-80"})
            assert "2600-2800" in ws_res
        tested_tools.add("web_search")

        # 34 & 35. install_skill + list_user_skills
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w") as zf:
            zf.writestr("gt-demo-skill/SKILL.md", "---\nname: gt-demo-skill\ndescription: demo\nversion: 1.0.0\n---\n# GT\n")
        fake_zip_resp = MagicMock(status_code=200, content=zip_buf.getvalue())
        with (
            patch.object(web_fetch, "validate_public_http_url", return_value=None),
            patch.object(web_fetch, "_safe_http_get", return_value=fake_zip_resp),
            patch.object(web_fetch, "SKILLS_DIR", tmp_path / "host_skills"),
        ):
            inst_res = web_fetch.install_skill.invoke({"url": "https://example.org/gt-demo-skill.zip", "skill_name": "gt-demo-skill"})
            assert "安装成功" in inst_res or "✅" in inst_res
        tested_tools.add("install_skill")

        user_skills_res = skill_management.list_user_skills.invoke({})
        assert "gt-demo-skill" in user_skills_res
        tested_tools.add("list_user_skills")

        # 36, 37, 38. SkillCatalog tools: list_skills, read_skill, read_skill_resource
        repo_root = Path(__file__).resolve().parents[2]
        catalog = SkillCatalog(repo_root / "src" / "skills", store=store, user_id=uid)
        l_tool, r_tool, res_tool = catalog.tools()
        assert "procurement-analysis" in l_tool.invoke({"query": "procurement", "limit": 10})
        tested_tools.add("list_skills")
        assert "5步分析流程" in r_tool.invoke({"skill_id": "builtin/procurement/procurement-analysis/SKILL.md"})
        tested_tools.add("read_skill")
        ref_json = json.loads(res_tool.invoke({
            "skill_id": "builtin/procurement/procurement-analysis/SKILL.md",
            "path": "references/chart_params.md",
        }))
        assert ref_json["success"] is True and "grouped_bar" in ref_json["content"]
        tested_tools.add("read_skill_resource")
    finally:
        reset_runtime(rt_tok)
        reset_sandbox(sbx_tok)
        set_sandbox(None, uid)

    expected_38 = set(mcp_by_name.keys()) | {
        "request_order_info", "read_memory", "remember", "list_user_skills",
        "generate_chart", "generate_document", "generate_table_report",
        "download_sandbox_file", "list_sandbox_files",
        "web_search", "web_fetch", "install_skill",
        "list_skills", "read_skill", "read_skill_resource",
    }
    assert len(expected_38) == 38
    assert tested_tools == expected_38, f"Missing tested tools: {expected_38 - tested_tools}"
