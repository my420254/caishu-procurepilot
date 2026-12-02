"""主入口：create_main_agent() —— 采枢（CaiShu）核心组装（严格 Fail-Closed、零兼容冗余）。"""
from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Optional

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, StoreBackend
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware

from .config import (
    INTERRUPT_ON_TOOLS,
    MAX_MODEL_CALLS,
    MAX_TOOL_CALLS,
    SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS,
    allowed_builtin_skills_for_role,
    filter_main_agent_tools,
    filter_tools_for_role,
    get_llm,
)
from .log_utils import agent_logger
from .memory.config import DEFAULT_MEMORY_CONFIG
from .memory.prompts import MAIN_SYSTEM_PROMPT, MEMORY_USAGE_PROMPT
from .schema import ProcurementContext

PROJECT_ROOT = Path(__file__).parent.parent.parent
SKILLS_DIR = PROJECT_ROOT / "src" / "skills"


def _upload_skills_to_sandbox(sandbox) -> None:
    """仅打包并上传公开的 `src/skills/` 目录到断网沙箱 `/skills/`（失败立即抛出 RuntimeError）。"""
    if not SKILLS_DIR.exists():
        raise RuntimeError(f"Skills directory missing: {SKILLS_DIR}")

    tar_stream = io.BytesIO()
    file_count = 0
    with tarfile.open(fileobj=tar_stream, mode="w:gz") as tar:
        for file_path in sorted(SKILLS_DIR.rglob("*")):
            if not file_path.is_file():
                continue
            rel = str(file_path.relative_to(SKILLS_DIR)).replace("\\", "/")
            parts = rel.split("/")
            if "__pycache__" in parts or file_path.name.endswith((".pyc", ".pyo")) or file_path.name == ".DS_Store":
                continue
            tar.add(str(file_path), arcname=rel)
            file_count += 1

    tar_stream.seek(0)
    data = tar_stream.read()

    archive_path = "/tmp/erp-agent-skills.tar.gz"
    responses = sandbox.upload_files([(archive_path, data)])
    errors = [getattr(item, "error", None) for item in responses]
    if not responses or any(errors):
        raise RuntimeError(f"skills archive upload failed: {errors or 'no response'}")

    unpack = sandbox.execute(
        f"mkdir -p /skills && tar -xzf '{archive_path}' -C /skills --no-same-owner --no-same-permissions && rm -f '{archive_path}'"
    )
    if unpack.exit_code != 0:
        raise RuntimeError(f"skills archive extraction failed: {unpack.output}")

    agent_logger.info(f"Skills synced to sandbox /skills ({file_count} files, {len(data)} bytes)")


def bootstrap_sandbox(sandbox) -> None:
    """初始化断网沙箱工作目录并同步内置采购技能。"""
    setup = sandbox.execute(
        "mkdir -p /workspace/charts /workspace/output /workspace/data /workspace/python-packages /skills"
    )
    if setup.exit_code != 0:
        raise RuntimeError(f"sandbox directory setup failed: {setup.output}")

    _upload_skills_to_sandbox(sandbox)
    agent_logger.info("Sandbox bootstrap complete: workspace dirs + core Skills restored")


def create_main_agent(
    user_context: Optional[ProcurementContext] = None,
    checkpointer=None,
    store=None,
    variant: str = "control_v1",
):
    """构建用户岗位隔离与变体隔离的主 Agent 实例（任何基础设施异常立即 Fail-Closed 抛错）。"""
    if user_context is None:
        user_context = ProcurementContext()

    agent_logger.info(f"Creating main agent for user={user_context.user_id}, role={user_context.role}, variant={variant}")

    llm = get_llm(thinking=False)
    grader_llm = get_llm(thinking=False)

    # 1. 受管断网 Docker 沙箱（严禁任何宿主机 LocalShell 逃生降级）
    from .backends.sandbox_holder import set_sandbox
    from .backends.sandbox_manager import sandbox_manager
    from .backends.sandbox_proxy import SandboxBackendProxy

    try:
        raw_sandbox = sandbox_manager.get_sandbox(user_context.user_id)
        sandbox_backend = SandboxBackendProxy(raw_sandbox)
        if not getattr(raw_sandbox, "_bootstrapped", False):
            bootstrap_sandbox(sandbox_backend)
            setattr(raw_sandbox, "_bootstrapped", True)
        set_sandbox(sandbox_backend, user_context.user_id)
    except Exception as exc:
        raise RuntimeError(f"Managed Docker sandbox unavailable (Fail-Closed): {exc}") from exc

    backend_routes = {}
    if store is not None:
        backend_routes["/memories/"] = StoreBackend(namespace=lambda _rt: (user_context.user_id,))
    composite_backend = CompositeBackend(default=sandbox_backend, routes=backend_routes)

    # 2. 装配工具并按员工岗位与主从边界物理裁剪
    from .progressive_skills import SLOT, ProgressiveSkillsMiddleware, SkillCatalog, attach_to_subagents
    from .tools.chart_generator import generate_chart
    from .tools.document_generator import generate_document, generate_table_report
    from .tools.download_sandbox_file import download_sandbox_file, list_sandbox_files
    from .tools.hitl_tools import request_order_info
    from .tools.mcp_client import load_mcp_tools_sync
    from .tools.web_fetch import web_fetch
    from .tools.web_search import web_search

    mcp_tools = load_mcp_tools_sync()
    custom_tools = [
        generate_chart,
        web_search,
        web_fetch,
        request_order_info,
        download_sandbox_file,
        list_sandbox_files,
        generate_document,
        generate_table_report,
    ]
    if DEFAULT_MEMORY_CONFIG.memory_tools_enabled:
        from .tools.memory_tools import read_memory, remember

        custom_tools.extend([read_memory, remember])

    skill_catalog = SkillCatalog(
        SKILLS_DIR,
        sandbox=True,
        allowed_builtin_skills=allowed_builtin_skills_for_role(user_context.role),
    )
    skill_read_tools = skill_catalog.tools()
    all_tools = mcp_tools + custom_tools + skill_read_tools

    role_tools = filter_tools_for_role(all_tools, user_context.role)
    main_tools = filter_main_agent_tools(role_tools)

    # 3. 加载子代理配置
    from .subagents.loader import get_delegation_context_prompt, load_subagent_configs, resolve_subagent_tools

    subagent_configs = load_subagent_configs()
    subagents = resolve_subagent_tools(subagent_configs, role_tools, role=user_context.role)
    attach_to_subagents(subagents, skill_catalog, skill_read_tools)
    active_subagent_names = {s["name"] for s in subagents}
    active_configs = [c for c in subagent_configs if c.get("name") in active_subagent_names]
    delegation_prompt = get_delegation_context_prompt(active_configs)

    # 4. 组装中间件栈与审查策略
    from .harness import HarnessPhaseMiddleware, load_harness_config
    from .middlewares.memory_consolidation import MemoryConsolidationMiddleware
    from .middlewares.memory_update import MemoryUpdateMiddleware
    from .middlewares.review_gate import ReviewExecutionGate, SafeRubricMiddleware
    from .middlewares.sandbox_health import SandboxHealthMiddleware
    from .middlewares.shadow_write_shield import ShadowWriteShieldMiddleware
    from .middlewares.skills_sync import SkillsSyncMiddleware
    from .middlewares.stock_idempotency import WriteIdempotencyMiddleware
    from .middlewares.tool_loop_guard import ToolLoopGuardMiddleware
    from .middlewares.warm_memory import WARM_MEMORY_SLOT, WarmMemoryMiddleware
    from .variants import get_variant_spec

    variant_spec = get_variant_spec(variant)
    harness_cfg = load_harness_config()
    harness_cfg = {**harness_cfg, "review": dict(harness_cfg.get("review") or {})}
    if variant_spec.review_mode_override is not None:
        harness_cfg["review"]["mode"] = variant_spec.review_mode_override
    if variant_spec.review_strategy_override is not None:
        harness_cfg["review"]["strategy"] = variant_spec.review_strategy_override
    if variant_spec.max_review_iterations is not None:
        harness_cfg["review"]["max_iterations"] = variant_spec.max_review_iterations

    review_cfg = harness_cfg["review"]
    review_max_iterations = int(review_cfg.get("max_iterations", 1))
    strategy = str(review_cfg.get("strategy", "hybrid") or "hybrid").strip().lower()
    router_timeout = float(review_cfg.get("router_timeout_seconds", 8) or 8)
    router_llm = (
        get_llm(thinking=False, timeout=router_timeout, max_retries=0, max_tokens=256)
        if strategy == "hybrid" and review_cfg.get("mode", "auto") != "never"
        else None
    )

    skills_sync_middleware = SkillsSyncMiddleware(skills_dir=SKILLS_DIR, sandbox_backend=sandbox_backend)
    skills_sync_middleware.prime_from_local()

    def _rehydrate_after_sandbox_rebuild(_replacement) -> None:
        bootstrap_sandbox(sandbox_backend)
        skills_sync_middleware.invalidate()
        skills_sync_middleware.sync_now()

    middlewares = [
        ShadowWriteShieldMiddleware(),
        WriteIdempotencyMiddleware(),
        ToolLoopGuardMiddleware(),
        SandboxHealthMiddleware(
            sandbox_manager=sandbox_manager,
            user_id=user_context.user_id,
            sandbox_backend=sandbox_backend,
            on_rebuild=_rehydrate_after_sandbox_rebuild,
            check_interval=SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS,
        ),
        HarnessPhaseMiddleware(config=harness_cfg, router_model=router_llm),
        WarmMemoryMiddleware(store=store, user_id=user_context.user_id),
        ProgressiveSkillsMiddleware(skill_catalog),
        skills_sync_middleware,
        MemoryUpdateMiddleware(store=store, user_id=user_context.user_id),
        MemoryConsolidationMiddleware(store=store, user_id=user_context.user_id),
        SafeRubricMiddleware(model=grader_llm, max_iterations=review_max_iterations),
        ReviewExecutionGate(harness_cfg),
        ModelCallLimitMiddleware(run_limit=MAX_MODEL_CALLS),
        ToolCallLimitMiddleware(run_limit=MAX_TOOL_CALLS),
    ]

    # 5. 构建按岗位角色裁剪的主控系统提示词
    from .memory.prompts import build_main_system_prompt

    system_prompt = build_main_system_prompt(
        user_id=user_context.user_id,
        username=user_context.username,
        role=user_context.role,
        warm_memory=WARM_MEMORY_SLOT,
        memory_tools_enabled=DEFAULT_MEMORY_CONFIG.memory_tools_enabled,
        delegation_prompt=delegation_prompt,
        prompt_append=variant_spec.prompt_append,
        skill_slot=SLOT,
    )

    main_tool_names = {getattr(t, "name", "") for t in main_tools}
    main_interrupt_on = {k: v for k, v in INTERRUPT_ON_TOOLS.items() if k in main_tool_names} or None

    agent = create_deep_agent(
        model=llm,
        tools=main_tools,
        system_prompt=system_prompt,
        middleware=middlewares,
        subagents=subagents if subagents else None,
        skills=None,
        memory=None,
        backend=composite_backend,
        interrupt_on=main_interrupt_on,
        checkpointer=checkpointer,
        store=store,
        name="procurement-main-agent",
    )

    try:
        setattr(agent, "_caishu_variant", variant_spec.name)
    except Exception:
        pass
    agent_logger.info(
        f"Main agent ready (variant={variant_spec.name}, role={user_context.role}): "
        f"{len(main_tools)} main tools, {len(subagents)} subagents"
    )
    return agent
