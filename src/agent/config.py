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
from langchain_deepseek import ChatDeepSeek
from .env_utils import get_env, get_env_int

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

# ============ MCP Server 配置 ============
MCP_SERVER_URL = get_env("MCP_SERVER_URL", "http://localhost:9000")
MCP_SSE_URL = f"{MCP_SERVER_URL}/sse"

# ============ 沙箱配置 ============
# 默认使用精简版 Python 3.11 镜像，具体安全加固参数由 backends/sandbox_setup.py 注入
SANDBOX_IMAGE = get_env("SANDBOX_IMAGE", "python:3.11-slim")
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
# 持久化前缀：按用户 ID 拆分命名空间，避免不同用户安装的自定义 Skill 互相覆盖或串读
SKILLS_STORE_NAMESPACE = ("persisted-skills",)
PREFERENCES_STORE_NAMESPACE = ("user-preferences",)


def skills_store_namespace(user_id: str) -> tuple[str, str]:
    """返回指定用户自定义 Skill 在 Store 中的隔离命名空间元组。

    安全边界：每个用户拥有独立的 `(prefix, user_id)` 命名空间，防止跨用户越权读取或污染。
    """
    return (*SKILLS_STORE_NAMESPACE, user_id)

# ============ Agent 配置 ============
# 防止模型死循环或过度调用工具导致资源耗尽的安全上限
MAX_MODEL_CALLS = get_env_int("MAX_MODEL_CALLS", 50)
MAX_TOOL_CALLS = get_env_int("MAX_TOOL_CALLS", 30)
SUMMARIZATION_THRESHOLD = 0.85  # 上下文窗口占用达到 85% 时触发自动摘要

# ============ 中断配置（人工审批门禁） ============
# 对订单创建/修改这类不可逆业务写操作强制启用 HITL 中断，仅允许审批通过或拒绝，
# 禁止模型绕过人工确认直接写入 ERP。
INTERRUPT_ON_TOOLS = {
    "order_create": {"allowed_decisions": ["approve", "reject"]},
    "order_update": {"allowed_decisions": ["approve", "reject"]},
}
