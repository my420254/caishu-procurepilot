"""
主入口：create_main_agent() + precompute_agent_context()
DeepAgent 核心组装 — 严格遵循 Harness Engineering 架构
"""
import io
import tarfile
from typing import Optional
from pathlib import Path

from deepagents import create_deep_agent, RubricMiddleware
from deepagents.backends import CompositeBackend, StoreBackend, LocalShellBackend
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
)

from .config import (
    get_llm,
    INTERRUPT_ON_TOOLS, skills_store_namespace,
    MAX_MODEL_CALLS, MAX_TOOL_CALLS,
    SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS,
)
from .schema import ProcurementContext
from .log_utils import agent_logger
from .memory.config import DEFAULT_MEMORY_CONFIG
from .memory.keeper import MemoryKeeper
from .memory.prompts import MAIN_SYSTEM_PROMPT, MEMORY_USAGE_PROMPT

# 项目路径
PROJECT_ROOT = Path(__file__).parent.parent.parent
SKILLS_DIR = PROJECT_ROOT / "src" / "skills"
MEMORY_DIR = Path(__file__).parent / "memory"


def _upload_skills_to_sandbox(sandbox) -> None:
    """仅打包并上传公开的 ``src/skills/`` 目录到沙箱 ``/skills/``。

    安全边界：严禁打包上传后端源码或密钥文件；上传/解压任一环节失败立即抛出 ``RuntimeError``（Fail-Closed）。
    """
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

    agent_logger.info(
        f"Skills synced to sandbox /skills ({file_count} files, {len(data)} bytes)"
    )


def bootstrap_sandbox(sandbox) -> None:
    """填充一个新领取或重建后的沙箱，使其可立即继续 Agent 工作。

    这个函数只使用稳定 Proxy 暴露的公开能力，因此健康检查重建后的同一个
    Agent、CompositeBackend 和工具对象都能继续复用。
    """
    setup = sandbox.execute(
        "mkdir -p /workspace/charts /workspace/output /workspace/data "
        "/workspace/python-packages /skills"
    )
    if setup.exit_code != 0:
        raise RuntimeError(f"sandbox directory setup failed: {setup.output}")

    _upload_skills_to_sandbox(sandbox)
    agent_logger.info("Sandbox bootstrap complete: workspace dirs + core Skills restored")


async def precompute_agent_context(
    user_id: str = "default_user",
    username: str = "用户",
    store=None,
) -> ProcurementContext:
    """
    预计算 Agent 上下文

    从 Store 加载用户历史偏好与 WARM 层记忆摘要，构造完整的 ProcurementContext。
    如果 Store 不可用则使用默认值。
    """
    preferences = {}
    warm_memory = ""

    if store is not None:
        try:
            namespace = ("user-preferences", user_id)
            items = store.search(namespace)
            for item in items:
                if item.key == "preferences" and isinstance(item.value, dict):
                    preferences.update(item.value)
            if preferences:
                agent_logger.info(f"Loaded preferences for {user_id}: {list(preferences.keys())}")
        except Exception as e:
            agent_logger.warning(f"Failed to load preferences: {e}")

        # WARM 层：语义记忆（偏好）+ 近期情节摘要，常驻注入系统提示词
        try:
            keeper = MemoryKeeper(store, user_id, DEFAULT_MEMORY_CONFIG)
            keeper.migrate_legacy_preferences()
            warm_memory = keeper.build_warm_brief()
            if not preferences:
                preferences.update(keeper.load_preferences())
        except Exception as e:
            agent_logger.warning(f"Failed to build warm memory: {e}")

    return ProcurementContext(
        user_id=user_id,
        username=username,
        preferences=preferences,
        warm_memory=warm_memory,
    )


def create_main_agent(
    user_context: Optional[ProcurementContext] = None,
    checkpointer=None,
    store=None,
    variant: str = "control_v1",
):
    """
    创建主 Agent 实例

    组装顺序（严格遵循文档）：
    1. LLM（DeepSeek）
    2. CompositeBackend 三层路由（default=sandbox, /memories/=Store, /persisted-skills/=Store）
    3. 工具加载（MCP + chart + web_search + hitl）
    4. 子Agent配置（YAML声明式）
    5. 中间件栈（7自定义 + 框架内置）
    6. 创建 Agent

    Args:
        user_context: 用户上下文（含偏好）
        checkpointer: LangGraph checkpointer（会话持久化）
        store: LangGraph store（跨会话存储）

    Returns:
        CompiledStateGraph - 可执行的 Agent 图
    """
    if user_context is None:
        user_context = ProcurementContext()

    agent_logger.info(f"Creating main agent for user: {user_context.user_id}")

    # ===== 1. 大语言模型（LLM） =====
    # flash 开思考会把一次查库存拖到几十秒。审查器单独构造，仍然关闭思考。
    llm = get_llm(thinking=False)
    grader_llm = get_llm(thinking=False)

    # ===== 2. 后端存储与沙箱组装（SandboxManager 生命周期 + 稳定 Proxy + CompositeBackend 三路路由） =====
    # Manager 负责用户级领取/恢复/重建；Proxy 保持 Agent 已持有的后端引用稳定。
    sandbox_manager_instance = None
    managed_sandbox = False
    try:
        from .backends.sandbox_manager import sandbox_manager
        from .backends.sandbox_proxy import SandboxBackendProxy
        from .backends.sandbox_holder import set_sandbox

        raw_sandbox = sandbox_manager.get_sandbox(user_context.user_id)
        sandbox_backend = SandboxBackendProxy(raw_sandbox)
        if not getattr(raw_sandbox, "_bootstrapped", False):
            bootstrap_sandbox(sandbox_backend)
            setattr(raw_sandbox, "_bootstrapped", True)
        sandbox_manager_instance = sandbox_manager
        managed_sandbox = True
        # 注册的是稳定 Proxy，而不是会在重建后失效的原始 Docker 连接。
        set_sandbox(sandbox_backend, user_context.user_id)
        agent_logger.info(
            f"Using managed Docker sandbox for {user_context.user_id}: "
            f"{sandbox_backend.container_name}"
        )
    except Exception as e:
        import os

        allow_local = (
            os.getenv("ALLOW_UNSAFE_LOCAL_SHELL", "false").strip().lower()
            in {"1", "true", "yes"}
        )
        if not allow_local:
            raise RuntimeError(
                f"Managed Docker sandbox unavailable; refusing unsafe LocalShell fallback: {e}"
            ) from e
        agent_logger.warning(
            f"Managed Docker sandbox unavailable ({e}), falling back to LocalShell (ALLOW_UNSAFE_LOCAL_SHELL=true)"
        )
        sandbox_backend = LocalShellBackend(virtual_mode=True)
        from .backends.sandbox_holder import set_sandbox
        set_sandbox(None, user_context.user_id)

    # deepagents >= 0.7 要求传入已初始化的 Backend 实例，
    # 不再接受旧版的 backend factory。
    backend_routes = {}
    if store is not None:
        backend_routes["/memories/"] = StoreBackend(
            namespace=lambda _rt: (user_context.user_id,),
        )
        backend_routes["/persisted-skills/"] = StoreBackend(
            namespace=lambda _rt: skills_store_namespace(user_context.user_id),
        )
    composite_backend = CompositeBackend(
        default=sandbox_backend,
        routes=backend_routes,
    )

    # ===== 3. 加载工具 =====
    from .tools.mcp_client import load_mcp_tools_sync
    from .tools.chart_generator import generate_chart
    from .tools.web_search import web_search
    from .tools.web_fetch import web_fetch, install_skill
    from .tools.skill_management import list_user_skills
    from .tools.hitl_tools import request_order_info
    from .tools.download_sandbox_file import download_sandbox_file, list_sandbox_files
    from .tools.document_generator import generate_document, generate_table_report

    mcp_tools = load_mcp_tools_sync()
    custom_tools = [generate_chart, web_search, web_fetch, install_skill, list_user_skills, request_order_info,
                    download_sandbox_file, list_sandbox_files,
                    generate_document, generate_table_report]

    # 三层记忆：COLD 层按需检索 + 显式写入（WARM 层已在系统提示词里常驻注入）
    if DEFAULT_MEMORY_CONFIG.memory_tools_enabled:
        from .tools.memory_tools import read_memory, remember
        custom_tools.extend([read_memory, remember])
    all_tools = mcp_tools + custom_tools

    # 按登录用户 JWT 角色执行权限继承与工具白名单物理裁剪
    from .config import (
        allowed_builtin_skills_for_role,
        filter_main_agent_tools,
        filter_tools_for_role,
    )

    # 提示词三层渐进披露独立于沙箱容器物理文件同步，支持中文路径且不占用多余上下文。
    from .progressive_skills import (
        SkillCatalog, ProgressiveSkillsMiddleware, attach_to_subagents, SLOT,
    )
    skill_catalog = SkillCatalog(
        SKILLS_DIR,
        store=store,
        user_id=user_context.user_id,
        sandbox=managed_sandbox,
        allowed_builtin_skills=allowed_builtin_skills_for_role(user_context.role),
    )
    skill_read_tools = skill_catalog.tools()
    all_tools.extend(skill_read_tools)

    role_tools = filter_tools_for_role(all_tools, user_context.role)
    main_tools = filter_main_agent_tools(role_tools)

    agent_logger.info(
        f"Tools loaded for role={user_context.role}: {len(mcp_tools)} MCP raw -> "
        f"{len(role_tools)} role-scoped -> {len(main_tools)} main-agent"
    )

    # ===== 4. 加载子Agent配置 =====
    from .subagents.loader import load_subagent_configs, resolve_subagent_tools, get_delegation_context_prompt
    subagent_configs = load_subagent_configs()
    subagents = resolve_subagent_tools(subagent_configs, role_tools, role=user_context.role)
    attach_to_subagents(subagents, skill_catalog, skill_read_tools)
    # 仅向主 Agent 注入当前角色实际激活的子代理委派协议
    active_subagent_names = {s["name"] for s in subagents}
    active_configs = [c for c in subagent_configs if c.get("name") in active_subagent_names]
    delegation_prompt = get_delegation_context_prompt(active_configs)

    # ===== 5. 组装中间件栈 =====
    # 自定义中间件
    from .middlewares.sandbox_health import SandboxHealthMiddleware
    from .middlewares.skills_sync import SkillsSyncMiddleware
    from .middlewares.user_skills_restore import UserSkillsRestoreMiddleware
    from .middlewares.memory_update import MemoryUpdateMiddleware
    from .middlewares.memory_consolidation import MemoryConsolidationMiddleware
    from .middlewares.warm_memory import WarmMemoryMiddleware, WARM_MEMORY_SLOT
    from .middlewares.stock_idempotency import WriteIdempotencyMiddleware
    from .middlewares.tool_loop_guard import ToolLoopGuardMiddleware
    from .middlewares.shadow_write_shield import ShadowWriteShieldMiddleware
    # Harness 阶段状态机 + 评审器（真 Harness 架构核心）
    from .harness import HarnessPhaseMiddleware, load_harness_config
    from .middlewares.review_gate import ReviewExecutionGate, SafeRubricMiddleware

    # 读取 Harness DSL 配置中的评审迭代上限，并应用当前 Variant 策略覆盖
    from .variants import get_variant_spec
    variant_spec = get_variant_spec(variant)
    _harness_config = load_harness_config()
    if isinstance(_harness_config, dict):
        _harness_config = {**_harness_config, "review": dict(_harness_config.get("review") or {})}
        if variant_spec.review_mode_override is not None:
            _harness_config["review"]["mode"] = variant_spec.review_mode_override
        if variant_spec.review_strategy_override is not None:
            _harness_config["review"]["strategy"] = variant_spec.review_strategy_override
        if variant_spec.max_review_iterations is not None:
            _harness_config["review"]["max_iterations"] = variant_spec.max_review_iterations
    _review_cfg = _harness_config.get("review", {}) if isinstance(_harness_config, dict) else {}
    _review_max_iterations = _review_cfg.get("max_iterations", 3)
    from .jev_router import build_review_router
    router_llm = build_review_router(_review_cfg)

    # 注意：create_deep_agent 内部已自动添加：
    # - SummarizationMiddleware（自动摘要 + compact_conversation 工具）
    # - 文件系统 (FilesystemMiddleware)、技能 (SkillsMiddleware)、子代理委派 (SubAgentMiddleware)
    # - 待办清单 (TodoListMiddleware)、工具补丁与内存记忆中间件
    # 我们只需添加自定义中间件 + 调用限制
    # 沙箱重建后不仅替换底层 Docker 连接，还要重新填充项目、基础 Skills 和
    # 用户持久化 Skills。两个中间件持有同一个稳定 Proxy，缓存必须一起失效。
    skills_sync_middleware = SkillsSyncMiddleware(
        skills_dir=SKILLS_DIR,
        sandbox_backend=sandbox_backend if managed_sandbox else None,
    )
    if managed_sandbox:
        skills_sync_middleware.prime_from_local()
    user_skills_restore_middleware = UserSkillsRestoreMiddleware(
        store=store,
        user_id=user_context.user_id,
        sandbox_backend=sandbox_backend if managed_sandbox else None,
    )

    def _rehydrate_after_sandbox_rebuild(_replacement) -> None:
        bootstrap_sandbox(sandbox_backend)
        skills_sync_middleware.invalidate()
        user_skills_restore_middleware.invalidate()
        # 立即回填，避免本次失败后的下一条请求才重新拥有 Skills。
        skills_sync_middleware.sync_now()
        user_skills_restore_middleware.restore_now()

    middlewares = [
        # 影子流量写操作零副作用屏障（正常流量零开销，仅在 shadow_execution_context 内物理短路写工具）
        ShadowWriteShieldMiddleware(),
        # 写操作重试复用同一次工具调用 id，并透传当前用户身份用于 SoD 校验。
        WriteIdempotencyMiddleware(),
        ToolLoopGuardMiddleware(),
        # --- 自定义中间件（执行顺序 1→7）---
        SandboxHealthMiddleware(
            sandbox_manager=sandbox_manager_instance,
            user_id=user_context.user_id,
            sandbox_backend=sandbox_backend if managed_sandbox else None,
            on_rebuild=_rehydrate_after_sandbox_rebuild if managed_sandbox else None,
            check_interval=SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS,
        ),                                                            # 1. 沙箱健康检查 + 重建
        HarnessPhaseMiddleware(router_model=router_llm),               # 2. 混合路由 + rubric 注入
        WarmMemoryMiddleware(store=store, user_id=user_context.user_id),
        ProgressiveSkillsMiddleware(skill_catalog),
        skills_sync_middleware,                                       # 3. 基础 Skills 同步
        user_skills_restore_middleware,                               # 4. 用户 Skills 恢复
        MemoryUpdateMiddleware(store=store, user_id=user_context.user_id),      # 5. 偏好提取（WARM）
        MemoryConsolidationMiddleware(store=store, user_id=user_context.user_id),   # 6. 情节归档 + 遗忘（COLD）
        # --- Harness 评审器（RubricMiddleware）---
        # 收到 rubric 后，grader 子Agent 结构化产出 satisfied/needs_revision/failed，
        # needs_revision 时自动打回模型重做，形成真实 Review 回路（非 prompt 软约束）
        SafeRubricMiddleware(model=grader_llm, max_iterations=_review_max_iterations),
        ReviewExecutionGate(_harness_config),  # after_agent 逆序：先升级，再审查
        # --- 框架内置中间件（调用限制）---
        ModelCallLimitMiddleware(run_limit=MAX_MODEL_CALLS),          # 模型调用上限
        ToolCallLimitMiddleware(run_limit=MAX_TOOL_CALLS),            # 工具调用上限
    ]

    # ===== 6. 构建系统提示词 =====
    system_prompt = MAIN_SYSTEM_PROMPT.format(
        user_id=user_context.user_id,
        username=user_context.username,
        preferences="以本次动态加载的记忆为准",
        warm_memory=WARM_MEMORY_SLOT,
    )
    if DEFAULT_MEMORY_CONFIG.memory_tools_enabled:
        system_prompt += MEMORY_USAGE_PROMPT
    # 注入子Agent委派上下文协议
    if delegation_prompt:
        system_prompt += delegation_prompt

    # ===== 6.5 仅注入动态目录占位符，正文/资源由只读工具按需返回 =====
    if variant_spec.prompt_append:
        system_prompt += variant_spec.prompt_append
    system_prompt += "\n" + SLOT

    # ===== 7. 创建 Agent =====
    # 自定义渐进披露支持中文路径；不再把全部 SKILL.md 放入系统提示。
    # skills=None 防止框架与本项目双重加载；文件仍由原同步/恢复中间件准备。
    main_tool_names = {getattr(t, "name", "") for t in main_tools}
    main_interrupt_on = {
        k: v for k, v in INTERRUPT_ON_TOOLS.items() if k in main_tool_names
    } or None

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
        f"Main agent created (variant={variant_spec.name}): {len(main_tools)} main tools, "
        f"{len(subagents)} subagents, {len(middlewares)} middlewares"
    )
    return agent
