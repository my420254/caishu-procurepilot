"""
全局配置模块。

统一管理以下运行期配置与安全边界默认值：
1. LLM 模型连接参数与思考模式开关（主模型 / 内部评审器 / 路由模型）；
2. PostgreSQL 持久化 DSN（Checkpointer 与沙箱映射缓存）；
3. MCP Server（ERP 业务工具服务）SSE 连接地址；
4. Docker 安全沙箱镜像、工作目录、预热池规模与闲置超时策略；
5. LangGraph Store 跨会话命名空间隔离规则；
6. 模型/工具调用熔断上限与高危写操作的人工审批门禁（`INTERRUPT_ON_TOOLS`）。
"""
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_deepseek import ChatDeepSeek


def load_env():
    """加载项目根目录的 `.env` 配置文件到进程环境变量（存在时覆盖同名已有变量）。"""
    env_file = Path(__file__).parent.parent.parent / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=True)


def get_env(key: str, default: str | None = None) -> str | None:
    """读取字符串环境变量，未设置时返回 `default`。"""
    return os.getenv(key, default)


def get_env_int(key: str, default: int = 0) -> int:
    """读取整数类型环境变量，未设置时返回 `default`。"""
    return int(os.getenv(key, str(default)))


load_env()

# ============ LLM 配置 ============
LLM_MODEL = get_env("LLM_MODEL", "deepseek-flash")
LLM_BASE_URL = get_env("LLM_BASE_URL", "https://api.deepseek.com")
LLM_API_KEY = get_env("DEEPSEEK_API_KEY", "")
LLM_TEMPERATURE = 0.1
LLM_MAX_TOKENS = 4096
LLM_REASONING_EFFORT = get_env("LLM_REASONING_EFFORT", "high")


def get_llm(*, thinking: bool = True, timeout: float | None = None,
            max_retries: int = 2, max_tokens: int = LLM_MAX_TOKENS) -> ChatDeepSeek:
    """获取 DeepSeek 模型实例。

    主 Agent 使用思考模式；需要强制结构化输出的内部评审器使用
    非思考模式，避免 DeepSeek 拒绝 ``tool_choice`` 参数。
    """
    common_kwargs = {
        "model": LLM_MODEL,
        "base_url": LLM_BASE_URL,
        "api_key": LLM_API_KEY,
        "max_tokens": max_tokens,
        "max_retries": max_retries,
    }
    if timeout is not None:
        common_kwargs["timeout"] = timeout
    if thinking:
        return ChatDeepSeek(
            **common_kwargs,
            reasoning_effort=LLM_REASONING_EFFORT,
            extra_body={"thinking": {"type": "enabled"}},
        )
    return ChatDeepSeek(
        **common_kwargs,
        temperature=LLM_TEMPERATURE,
        extra_body={"thinking": {"type": "disabled"}},
    )


# ============ PostgreSQL 配置 ============
POSTGRES_DSN = get_env(
    "POSTGRES_DSN",
    get_env("ERP_DSN", "postgresql://postgres:123456@127.0.0.1:15432/erp"),
)

# ============ MCP Server 配置（官方单端点 Streamable HTTP） ============
MCP_SERVER_URL = get_env("MCP_SERVER_URL", "http://localhost:9000").rstrip("/")
MCP_HTTP_URL = f"{MCP_SERVER_URL}/mcp"

# ============ 沙箱配置 ============
# 默认使用预打包依赖与中文字体的断网镜像（基于 python:3.11-slim + Dockerfile.sandbox 构建）
SANDBOX_IMAGE = get_env("SANDBOX_IMAGE", "erp-sandbox:latest")
SANDBOX_NETWORK_MODE = get_env("SANDBOX_NETWORK_MODE", "none")
SANDBOX_WORK_DIR = "/workspace"
SANDBOX_SKILLS_DIR = "/skills"
SANDBOX_MEMORIES_DIR = "/memories"
SANDBOX_WARM_POOL_SIZE = get_env_int("SANDBOX_WARM_POOL_SIZE", 1)
SANDBOX_IDLE_TIMEOUT_MINUTES = get_env_int("SANDBOX_IDLE_TIMEOUT_MINUTES", 30)
SANDBOX_MAINTENANCE_INTERVAL_SECONDS = get_env_int(
    "SANDBOX_MAINTENANCE_INTERVAL_SECONDS", 60
)
SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS = get_env_int(
    "SANDBOX_HEALTH_CHECK_INTERVAL_SECONDS", 30
)

# ============ Store 命名空间 ============
PREFERENCES_STORE_NAMESPACE = ("memories",)

# ============ Agent 配置 ============
# 防止模型死循环或过度调用工具导致资源耗尽的安全上限
MAX_MODEL_CALLS = get_env_int("MAX_MODEL_CALLS", 12)
MAX_TOOL_CALLS = get_env_int("MAX_TOOL_CALLS", 12)
SUMMARIZATION_THRESHOLD = 0.85  # 上下文窗口占用达到 85% 时触发自动摘要

# ============ 权限继承（三权分立角色工具白名单） ============
# 15 个只读 MCP 查询工具（所有已登录角色均可继承）
MCP_READONLY_TOOLS: frozenset[str] = frozenset({
    # 物料 (4)
    "part_get",
    "part_search",
    "part_by_supplier",
    "part_page",
    # 库存 (4)
    "inventory_warning",
    "inventory_page",
    "inventory_check",
    "inventory_get",
    # 供应商 (3)
    "supplier_search",
    "supplier_page",
    "supplier_get",
    # 采购订单 (4)
    "order_page",
    "order_get",
    "order_search",
    "order_statistics",
})

# 8 个写操作 MCP 工具（受角色白名单 + 写前人工确认双重门禁保护）
MCP_WRITE_TOOLS: frozenset[str] = frozenset({
    "part_create",
    "inventory_inbound",
    "inventory_outbound",
    "supplier_create",
    "supplier_update_status",
    "order_create",
    "order_update",
    "order_update_status",
})

ALL_MCP_TOOLS: frozenset[str] = MCP_READONLY_TOOLS | MCP_WRITE_TOOLS

# 三权分立 + 管理员角色工具白名单：
# - buyer（采购员）：只读 + 提单/改草稿（物理隔离审批与出入库）
# - approver（审批主管）：只读 + 提单/改单 + 一级审批（受 SoD 硬校验防自批）
# - warehouse（仓管员）：只读 + 出入库（管物不批钱）
# - admin（管理员）：全量 23 个原子工具
ROLE_MCP_TOOL_ALLOWLIST: dict[str, frozenset[str]] = {
    "buyer": MCP_READONLY_TOOLS | {"order_create", "order_update"},
    "approver": MCP_READONLY_TOOLS | {"order_create", "order_update", "order_update_status"},
    "warehouse": MCP_READONLY_TOOLS | {"inventory_inbound", "inventory_outbound"},
    "admin": ALL_MCP_TOOLS,
}

# 采购商务专属的非 MCP 工具（仓管员与未知角色不挂载）
PROCUREMENT_ONLY_CUSTOM_TOOLS: frozenset[str] = frozenset({
    "request_order_info",
    "web_search",
    "web_fetch",
})

# 任务级主从隔离（路线 B / CaMeL 防间接提示词注入）：
# 主 Agent 物理剥离外网抓取、沙箱重报表生成与订单交易工具，强制分别下沉到
# procurement-analyst（0 写工具）与 procurement-order（0 外网工具）子图。
ANALYST_EXCLUSIVE_TOOLS: frozenset[str] = frozenset({
    "web_search",
    "web_fetch",
    "generate_chart",
    "generate_document",
    "generate_table_report",
})

ORDER_SUBAGENT_EXCLUSIVE_TOOLS: frozenset[str] = frozenset({
    "order_create",
    "order_update",
    "order_update_status",
    "request_order_info",
})

SUBAGENT_EXCLUSIVE_TOOLS: frozenset[str] = (
    ANALYST_EXCLUSIVE_TOOLS | ORDER_SUBAGENT_EXCLUSIVE_TOOLS
)


def filter_main_agent_tools(role_tools: list) -> list:
    """在用户 RBAC 合法工具池之上，剔除子代理专属工具，得到主 Agent 实际挂载工具列表。"""
    return [t for t in role_tools if getattr(t, "name", "") not in SUBAGENT_EXCLUSIVE_TOOLS]

ROLE_CUSTOM_TOOL_DENYLIST: dict[str, frozenset[str]] = {
    "buyer": frozenset(),
    "approver": frozenset(),
    "warehouse": PROCUREMENT_ONLY_CUSTOM_TOOLS,
    "admin": frozenset(),
}

# 仓管员与未知角色仅可见仓储补货与报表生成内置 Skill（隐藏比价/抓网页报价技能）
WAREHOUSE_BUILTIN_SKILLS: frozenset[str] = frozenset({
    "inventory-optimizer",
    "report-generator",
})

ROLE_BUILTIN_SKILL_ALLOWLIST: dict[str, frozenset[str] | None] = {
    "buyer": None,
    "approver": None,
    "warehouse": WAREHOUSE_BUILTIN_SKILLS,
    "admin": None,
}


def allowed_builtin_skills_for_role(role: str) -> frozenset[str] | None:
    """返回当前角色允许访问的内置 Skill 名称集合；返回 None 表示全量允许。"""
    return ROLE_BUILTIN_SKILL_ALLOWLIST.get(str(role or "").strip(), WAREHOUSE_BUILTIN_SKILLS)


def filter_tools_for_role(tools: list, role: str) -> list:
    """按登录用户 JWT 角色物理裁剪 MCP 工具与非 MCP 自定义工具；未知角色降级为最小只读集合。"""
    role_key = str(role or "").strip()
    allowed_mcp = ROLE_MCP_TOOL_ALLOWLIST.get(role_key, MCP_READONLY_TOOLS)
    denied_custom = ROLE_CUSTOM_TOOL_DENYLIST.get(role_key, PROCUREMENT_ONLY_CUSTOM_TOOLS)
    filtered = []
    for tool in tools:
        name = getattr(tool, "name", "")
        if name in ALL_MCP_TOOLS and name not in allowed_mcp:
            continue
        if name in denied_custom:
            continue
        filtered.append(tool)
    return filtered


# ============ 中断配置（各自会话独立写前人工确认） ============
# 所有 8 个外部 ERP 写工具均强制启用 Pre-Write HITL 中断，
# 由会话合法持有者本人核对参数后确认（approve / edit / reject），防止大模型幻觉误写入。
INTERRUPT_ON_TOOLS = {
    "order_create": {"allowed_decisions": ["approve", "edit", "reject"]},
    "order_update": {"allowed_decisions": ["approve", "edit", "reject"]},
    "order_update_status": {"allowed_decisions": ["approve", "reject"]},
    "inventory_inbound": {"allowed_decisions": ["approve", "edit", "reject"]},
    "inventory_outbound": {"allowed_decisions": ["approve", "edit", "reject"]},
    "part_create": {"allowed_decisions": ["approve", "edit", "reject"]},
    "supplier_create": {"allowed_decisions": ["approve", "edit", "reject"]},
    "supplier_update_status": {"allowed_decisions": ["approve", "reject"]},
}
