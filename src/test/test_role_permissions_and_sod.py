"""Issue 02 边界测试：权限继承（Role-Scoped Tools）、各自会话独立写前确认与 SoD 防自批。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _fake_tool(name: str):
    return SimpleNamespace(name=name)


ALL_23_MCP_NAMES = (
    # Parts (5)
    "part_get",
    "part_search",
    "part_by_supplier",
    "part_page",
    "part_create",
    # Inventory (6)
    "inventory_warning",
    "inventory_page",
    "inventory_check",
    "inventory_get",
    "inventory_inbound",
    "inventory_outbound",
    # Suppliers (5)
    "supplier_search",
    "supplier_page",
    "supplier_get",
    "supplier_create",
    "supplier_update_status",
    # Orders (7)
    "order_page",
    "order_get",
    "order_search",
    "order_statistics",
    "order_create",
    "order_update",
    "order_update_status",
)

CUSTOM_TOOL_NAMES = (
    "generate_chart",
    "web_search",
    "web_fetch",
    "request_order_info",
    "read_memory",
)


def test_role_scoped_tool_filtering_separation_of_duties():
    from src.agent.config import (
        INTERRUPT_ON_TOOLS,
        MCP_READONLY_TOOLS,
        MCP_WRITE_TOOLS,
        ROLE_MCP_TOOL_ALLOWLIST,
        filter_tools_for_role,
    )

    assert len(MCP_READONLY_TOOLS) == 15
    assert len(MCP_WRITE_TOOLS) == 8
    assert MCP_READONLY_TOOLS.isdisjoint(MCP_WRITE_TOOLS)
    assert len(MCP_READONLY_TOOLS | MCP_WRITE_TOOLS) == 23

    # All 8 ERP write tools must require Pre-Write HITL
    assert set(INTERRUPT_ON_TOOLS.keys()) >= MCP_WRITE_TOOLS

    all_tools = [_fake_tool(n) for n in ALL_23_MCP_NAMES + CUSTOM_TOOL_NAMES]

    buyer_names = {t.name for t in filter_tools_for_role(all_tools, "buyer")}
    assert buyer_names == set(MCP_READONLY_TOOLS) | {"order_create", "order_update"} | set(CUSTOM_TOOL_NAMES)
    assert "order_update_status" not in buyer_names
    assert "inventory_inbound" not in buyer_names
    assert "inventory_outbound" not in buyer_names
    assert "part_create" not in buyer_names
    assert "supplier_create" not in buyer_names

    approver_names = {t.name for t in filter_tools_for_role(all_tools, "approver")}
    assert approver_names == set(MCP_READONLY_TOOLS) | {
        "order_create",
        "order_update",
        "order_update_status",
    } | set(CUSTOM_TOOL_NAMES)
    assert "inventory_inbound" not in approver_names

    warehouse_names = {t.name for t in filter_tools_for_role(all_tools, "warehouse")}
    assert warehouse_names == set(MCP_READONLY_TOOLS) | {
        "inventory_inbound",
        "inventory_outbound",
        "generate_chart",
        "read_memory",
    }
    assert "order_create" not in warehouse_names
    assert "order_update_status" not in warehouse_names
    assert "request_order_info" not in warehouse_names
    assert "web_search" not in warehouse_names
    assert "web_fetch" not in warehouse_names

    admin_names = {t.name for t in filter_tools_for_role(all_tools, "admin")}
    assert admin_names == set(ALL_23_MCP_NAMES) | set(CUSTOM_TOOL_NAMES)

    # Unknown role falls back strictly to readonly + minimal safe custom tools
    unknown_names = {t.name for t in filter_tools_for_role(all_tools, "guest")}
    assert unknown_names == set(MCP_READONLY_TOOLS) | {"generate_chart", "read_memory"}
    assert set(ROLE_MCP_TOOL_ALLOWLIST.keys()) == {"buyer", "approver", "warehouse", "admin"}


def test_warehouse_role_supported_in_jwt_auth(monkeypatch: pytest.MonkeyPatch):
    from src.api_view.auth import create_access_token, verify_access_token

    secret = "test-warehouse-jwt-secret"
    token = create_access_token("wh-01", "仓管员A", "warehouse", secret=secret)
    ident = verify_access_token(token, secret=secret)
    assert ident.user_id == "wh-01"
    assert ident.role == "warehouse"


def test_assert_resume_permission_owner_loop_and_cross_tenant_isolation():
    from src.api_view.auth import UserIdentity, assert_resume_permission

    buyer_a = UserIdentity(user_id="buyer-a", username="采购A", role="buyer")
    buyer_b = UserIdentity(user_id="buyer-b", username="采购B", role="buyer")
    approver_1 = UserIdentity(user_id="approver-1", username="主管1", role="approver")
    admin_1 = UserIdentity(user_id="admin-1", username="管理员", role="admin")

    # 1. Missing session -> 404
    with pytest.raises(HTTPException) as exc_404:
        assert_resume_permission(buyer_a, None, {"decisions": [{"type": "approve"}]})
    assert exc_404.value.status_code == 404

    # 2. Owner can approve/edit/reject their own session (no 403 deadlock)
    for decision in ("approve", "edit", "reject"):
        assert_resume_permission(buyer_a, "buyer-a", {"decisions": [{"type": decision}]})
        assert_resume_permission(approver_1, "approver-1", {"decisions": [{"type": decision}]})

    # 3. Cross-tenant resume is strictly 403 for non-admin (including approver!)
    for actor in (buyer_b, approver_1):
        with pytest.raises(HTTPException) as exc_403:
            assert_resume_permission(actor, "buyer-a", {"decisions": [{"type": "approve"}]})
        assert exc_403.value.status_code == 403

    # 4. Admin can resume
    assert_resume_permission(admin_1, "buyer-a", {"decisions": [{"type": "approve"}]})


def test_role_scoped_builtin_skills_filtering():
    from src.agent.config import allowed_builtin_skills_for_role
    from src.agent.progressive_skills import SkillCatalog

    skills_dir = ROOT / "src" / "skills"

    # Warehouse sees only inventory-optimizer, report-generator, and skill-management
    wh_catalog = SkillCatalog(
        skills_dir,
        allowed_builtin_skills=allowed_builtin_skills_for_role("warehouse"),
    )
    wh_entries, _ = wh_catalog.entries()
    wh_names = {e["name"] for e in wh_entries}
    assert wh_names == {"inventory-optimizer", "report-generator", "skill-management"}

    # Warehouse can read inventory-optimizer, but is blocked from procurement web/price skills
    content, _ = wh_catalog.read("builtin/procurement/inventory-optimizer/SKILL.md")
    assert "库存优化" in content
    for blocked_id in (
        "builtin/procurement/web-content-fetcher/SKILL.md",
        "builtin/procurement/web-scraper/SKILL.md",
        "builtin/procurement/price-comparison/SKILL.md",
    ):
        with pytest.raises(ValueError):
            wh_catalog.read(blocked_id)

    # Buyer, approver, and admin see all 9 builtin skills
    for role in ("buyer", "approver", "admin"):
        cat = SkillCatalog(
            skills_dir,
            allowed_builtin_skills=allowed_builtin_skills_for_role(role),
        )
        entries, _ = cat.entries()
        assert len(entries) == 9
        assert "web-content-fetcher" in {e["name"] for e in entries}
