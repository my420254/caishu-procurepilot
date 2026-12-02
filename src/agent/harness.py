"""
Harness 编排模块（真 Harness 架构核心）

职责：
1. HarnessPhaseState — 扩展 LangGraph 状态（phase / plan / review_result）
2. load_harness_config — 加载声明式 DSL 配置（harness_config.yaml）
3. build_rubric / detect_task_type — 按任务类型生成评审标准
4. HarnessPhaseMiddleware — 阶段状态机 + rubric 注入

设计说明：
- 阶段（phase）不再是 chat.py 里的正则猜测，而是 graph state 中的结构化字段，
  由中间件在钩子中写入，可被 checkpoint 持久化、可被 values 流读取。
- 评审（review）交给框架原生 RubricMiddleware：注入 rubric 后，
  其 grader 子Agent 会结构化产出 satisfied / needs_revision / failed 判定，
  needs_revision 时自动打回模型重做，形成真正的 Review 回路。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any

import yaml
from typing_extensions import NotRequired

from langchain.agents.middleware import AgentMiddleware, Runtime
from langchain.agents.middleware.types import AgentState, PrivateStateAttr

from .schema import Phase, ReviewResult, Plan, PlanStep
from .log_utils import agent_logger

# DSL 配置文件路径
HARNESS_CONFIG_PATH = Path(__file__).parent / "harness_config.yaml"


class HarnessPhaseState(AgentState):
    """Harness 扩展状态：在 DeepAgentState 基础上增加阶段/计划/评审字段。

    通过 HarnessPhaseMiddleware.state_schema 声明，由框架自动合并进 graph state，
    因此这些字段会出现在 checkpoint 和 values 流中（可观测、可恢复）。
    """

    phase: NotRequired[str]
    """当前阶段：planning / executing / reviewing / result（见 schema.Phase）"""

    plan: NotRequired[dict]
    """结构化任务规划（schema.Plan 序列化后的 dict）"""

    review_result: NotRequired[dict]
    """评审结果（schema.ReviewResult 序列化后的 dict）"""

    _harness_rubric_source: NotRequired[Annotated[str, PrivateStateAttr]]
    """记录 rubric 是否由本中间件自动注入，用于跨 checkpoint 清理旧 rubric。"""

    review_decision: NotRequired[dict]
    _review_start: NotRequired[Annotated[int, PrivateStateAttr]]
    _review_write_attempted: NotRequired[Annotated[bool, PrivateStateAttr]]
    _review_signals: NotRequired[Annotated[list[str], PrivateStateAttr]]


def load_harness_config(config_path: Path | None = None) -> dict[str, Any]:
    """加载 Harness DSL 配置；文件缺失或 YAML 格式损坏时立即显式抛错（Fail-Closed）。"""
    path = Path(config_path) if config_path is not None else HARNESS_CONFIG_PATH
    if not path.exists():
        raise FileNotFoundError(f"Harness config not found at {path}")

    try:
        with open(path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
    except Exception as exc:
        raise ValueError(f"Harness config YAML invalid at {path}: {exc}") from exc

    if not isinstance(config, dict) or not config:
        raise ValueError(f"Harness config at {path} must be a non-empty YAML mapping")
    return config


def detect_task_type(messages: list[Any], config: dict[str, Any]) -> str:
    """根据用户消息识别任务类型，用于选择对应的评审标准。

    规则：取最近一条 HumanMessage 的文本，按 task_types 的关键词命中判定。
    多个类型命中时取关键词命中数量最多者；无命中返回 "default"。
    """
    task_types = config.get("task_types", {})
    if not task_types:
        return "default"

    # 收集用户消息文本（取最近的人类消息）
    user_text = ""
    for msg in reversed(messages or []):
        if getattr(msg, "type", "") == "human":
            user_text = str(getattr(msg, "content", "") or "")
            break

    if not user_text:
        return "default"

    best_type, best_score = "default", 0
    for task_type, spec in task_types.items():
        keywords = spec.get("keywords", []) if isinstance(spec, dict) else []
        score = sum(1 for kw in keywords if kw in user_text)
        if score > best_score:
            best_type, best_score = task_type, score

    return best_type


# 多步分析、写操作、图表报告导出与明确复核词才触发独立 Grader 审查；
# 单跳确定性只读查询（查零件/库存预警/供应商/单笔订单）一律走 plain_lookup 免审快路。
_DEFAULT_REVIEW_TRIGGER_KEYWORDS = (
    "统计", "分析", "对比", "比较", "评估", "趋势", "汇总",
    "报表", "报告", "图表", "柱状图", "折线图", "饼图", "雷达图",
    "下单", "创建", "新增", "修改", "更新", "删除", "审批", "审核",
    "入库", "出库", "补货", "建议", "方案",
    "生成", "导出", "下载", "批量", "复核", "审查", "评审", "验收", "请帮我做",
)

_DEFAULT_TRIVIAL_PATTERNS = (
    re.compile(
        r"^(?:你好|您好|嗨|哈喽|hello|hi|hey|早上好|晚上好|晚安|谢谢|感谢|多谢|"
        r"在吗|你是谁|再见|拜拜|好的|好哒|收到|明白|了解|ok|okay|行|嗯|嗯嗯)"
        r"[!！。,.，、\s~～]*$",
        re.IGNORECASE,
    ),
)


def latest_human_text(messages: list[Any] | None) -> str:
    """提取当前请求最近一条人类消息的纯文本内容。"""
    for msg in reversed(messages or []):
        if getattr(msg, "type", "") != "human":
            continue
        content = getattr(msg, "content", "") or ""
        if isinstance(content, list):
            # 多模态消息只取文本块；图片本身不应让简单请求触发 grader。
            content = " ".join(
                str(block.get("text", ""))
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        return re.sub(r"\s+", " ", str(content)).strip()
    return ""


def should_use_grader(messages: list[Any] | None, config: dict[str, Any]) -> bool:
    """判断本次请求是否需要调用 grader。

    ``review.mode`` 支持三种模式：

    * ``auto``（默认）：问候/感谢等短对话放行，业务查询和多步任务审查；
    * ``always``：兼容旧行为，每次有用户输入都审查；
    * ``never``：临时关闭审查。

    自动模式只做本地字符串判断，避免为了省 grader 调用而新增一次 LLM 调用。
    """
    review_config = config.get("review", {}) if isinstance(config, dict) else {}
    review_config = review_config if isinstance(review_config, dict) else {}
    mode = str(review_config.get("mode", "auto")).strip().lower()
    text = latest_human_text(messages)

    if mode == "never":
        return False
    if mode == "always":
        return bool(text)
    if not text:
        return False

    for pattern in _DEFAULT_TRIVIAL_PATTERNS:
        if pattern.fullmatch(text):
            return False

    # 纯概念解释不需要访问 ERP 数据，也不必为它额外启动 grader
    if re.fullmatch(
        r"(?:(?:请)?解释(?:一下)?[\w\-/]{1,12}(?:是什么(?:意思)?)?|什么是[\w\-/]{1,12}|[\w\-/]{1,12}是什么(?:意思)?)[？?。！!\s]*",
        text,
    ):
        return False

    # 单跳确定性只读查询免审快路（与 ReviewPolicy.rule 保持严格一致）
    from .review_policy import plain_lookup

    if plain_lookup(text):
        return False

    configured_keywords = review_config.get("trigger_keywords")
    if isinstance(configured_keywords, list):
        trigger_keywords = tuple(str(item) for item in configured_keywords if item)
    else:
        trigger_keywords = _DEFAULT_REVIEW_TRIGGER_KEYWORDS

    if any(keyword in text for keyword in trigger_keywords):
        return True
    if detect_task_type(messages or [], config) != "default":
        return True

    # 没有明确业务动作但内容较长时，通常是多约束、多步骤请求，进入审查。
    try:
        min_length = int(review_config.get("min_length", 60))
    except (TypeError, ValueError):
        min_length = 60
    return len(text) >= max(1, min_length)


def build_rubric(task_type: str, config: dict[str, Any]) -> str:
    """按任务类型生成评审标准（rubric）字符串。

    RubricMiddleware 收到该字符串后，会由 grader 子Agent 逐条对照
    执行记录（transcript）打分，驱动"是否重做"的判定。
    """
    rubrics = config.get("rubrics", {})
    rubric = rubrics.get(task_type) or rubrics.get("default", "")
    return rubric.strip()


def _build_plan_from_todos(todos: list | None) -> dict | None:
    """将 TodoListMiddleware 的 todos 转换为结构化 Plan（让 Plan/PlanStep 模型真正生效）。

    todos 格式（框架产出）: [{content: str, status: "pending"|"in_progress"|"completed"}]
    Plan 格式（Harness 结构化）: {steps: [{id, content, status, result}], created_at, current_step}

    Returns:
        Plan.model_dump() 或 None（todos 为空时）
    """
    if not todos:
        return None

    steps: list[PlanStep] = []
    current_step: str | None = None
    for i, t in enumerate(todos):
        if not isinstance(t, dict):
            continue
        content = t.get("content", "")
        status = t.get("status", "pending")
        step_id = f"step-{i}"
        steps.append(PlanStep(id=step_id, content=content, status=status))
        if status == "in_progress" and current_step is None:
            current_step = step_id

    return Plan(steps=steps, current_step=current_step).model_dump()


class HarnessPhaseMiddleware(AgentMiddleware):
    """Harness 阶段状态机中间件。

    职责：
    - before_agent: 按需识别请求 → 仅对业务/多步任务注入 rubric → 置 phase=planning
    - after_agent:  置 phase=result（终态）

    阶段字段写入 state，供 chat.py 从 values 流读取并向前端发射结构化 SSE 事件，
    替代原先对 LLM 输出文本的正则猜测。
    """

    state_schema = HarnessPhaseState

    def __init__(
        self,
        config_path: Path | None = None,
        router_model=None,
        *,
        config: dict[str, Any] | None = None,
    ):
        self._config = dict(config) if config is not None else load_harness_config(config_path)
        from .review_policy import ReviewPolicy
        self._review_policy = ReviewPolicy(self._config, router_model)
        self.tools = []

    @property
    def name(self) -> str:
        return "HarnessPhaseMiddleware"

    def before_agent(self, state: Any, runtime: Runtime) -> dict[str, Any] | None:
        """执行前：按需注入 rubric + 置初始阶段为 planning。

        ``RubricMiddleware`` 本身是 state-driven 的：只有 state 中存在 rubric
        才会调用 grader。这里不再无条件注入 default rubric，因此“你好”等
        简单请求不会产生额外的审查模型调用。
        """
        return {"phase": Phase.planning.value, **self._review_policy.start(state)}

    async def abefore_agent(self, state: Any, runtime: Runtime) -> dict[str, Any] | None:
        return {"phase": Phase.planning.value, **await self._review_policy.astart(state)}

    def after_model(self, state: Any, runtime: Runtime) -> dict[str, Any] | None:
        """模型返回后：跟踪阶段 + 同步结构化 plan。

        - 模型产出工具调用 → 置 phase=executing（结构性写入，非正则猜测）
        - 将 TodoListMiddleware 的 todos 同步为结构化 Plan 写入 plan 字段
        """
        updates: dict[str, Any] = {}

        messages = state.get("messages", [])
        if messages and getattr(messages[-1], "tool_calls", None):
            updates["phase"] = Phase.executing.value

        # 同步 todos → plan（让 plan 字段真正生效）
        todos = state.get("todos")
        if todos:
            plan = _build_plan_from_todos(todos)
            if plan:
                updates["plan"] = plan

        return updates or None

    def after_agent(self, state: Any, runtime: Runtime) -> dict[str, Any] | None:
        """执行后：根据评审状态置终态阶段 + 构建结构化评审结果。

        说明：after_agent 钩子按逆序执行，RubricMiddleware（注册在本中间件之后）
        会先完成 grading 并更新 _rubric_status，故此处可读取其私有状态。
        """
        updates: dict[str, Any] = {}

        # 从 RubricMiddleware 的私有状态构建结构化评审结果（持久化到 checkpoint）
        # 只在本次 state 仍有 rubric 时读取 status。简单请求会清空自动 rubric，
        # 不能把上一个复杂请求的终态 review_result 误带到本次响应。
        status = state.get("_rubric_status") if state.get("rubric") else None
        if status:
            evaluations = state.get("_rubric_evaluations") or []
            last = evaluations[-1] if evaluations else {}
            review_result = ReviewResult(
                verdict=status,
                explanation=last.get("explanation", ""),
                criteria=[dict(c) for c in last.get("criteria", [])],
                iteration=last.get("iteration", 0),
            )
            updates["review_result"] = review_result.model_dump()

        # 最终同步 plan（含评审后的最终步骤状态）
        todos = state.get("todos")
        if todos:
            plan = _build_plan_from_todos(todos)
            if plan:
                updates["plan"] = plan

        # 阶段流转：needs_revision 表示评审未通过、将打回重做 → reviewing；
        # 其余（satisfied/failed/超限/异常/无 rubric）均为终态 → result
        if status == "needs_revision":
            updates["phase"] = Phase.reviewing.value
        else:
            updates["phase"] = Phase.result.value

        return updates
