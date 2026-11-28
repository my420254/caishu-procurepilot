"""基于执行证据升级评审路由的门禁与安全单次评审器。

核心职责：
- Execution evidence 补救：即便前置混合路由判定为 skip，一旦本轮实际发生了写工具调用、
  子代理委派或工具报错，立即在 after_agent 阶段补开独立审查；
- 写操作防重放：若本轮尝试了写操作/委派，限制独立审查器最多执行 1 轮单次评审（不打回重做），
  防止重复执行订单创建或出入库扣减。
"""
import json
from deepagents import RubricMiddleware
from langchain.agents.middleware import AgentMiddleware, hook_config
from ..harness import HarnessPhaseState
from ..review_policy import ReviewRoute, compose_rubric, reset_grading


def execution_signals(state):
    """扫描本轮起始偏移 `_review_start` 之后产生的消息，提取执行信号与写操作尝试标识。"""
    messages = state.get("messages", [])[state.get("_review_start", 0):]
    signals = set()
    writes = False
    calls = []
    for m in messages:
        for call in getattr(m, "tool_calls", []) or []:
            name = call.get("name", "").lower()
            calls.append(name)
            if any(word in name for word in ("create", "update", "delete", "remove", "inbound", "outbound", "stock_in", "stock_out", "adjust", "execute", "install")):
                writes = True
                signals.add("write_or_execution_attempt")
            if name == "task":
                # 子 Agent 内部工具调用轨迹可能不会直接透传到父图 state 中；
                # 为防误触发写重放，将 task 委派保守标记为不可自动打回重做。
                writes = True
                signals.add("delegated_task")
        if getattr(m, "type", "") == "tool":
            content = getattr(m, "content", "")
            error = getattr(m, "status", "") == "error"
            if isinstance(content, str):
                try:
                    data = json.loads(content)
                    error |= isinstance(data, dict) and (data.get("success") is False or bool(data.get("error")))
                except (ValueError, TypeError):
                    error |= content.lstrip().lower().startswith(("error", "错误", "失败"))
            if error:
                signals.add("tool_error")
    if len(calls) >= 3:
        signals.add("multiple_tool_calls")
    if len({n for n in calls if any(x in n for x in ("search", "fetch", "query"))}) >= 2:
        signals.add("multiple_sources")
    return sorted(signals), writes


class ReviewExecutionGate(AgentMiddleware):
    """执行信号门禁中间件（务必注册在 SafeRubricMiddleware 之后，利用逆序先于评审器触发）。"""
    state_schema = HarnessPhaseState

    def __init__(self, config):
        self.config = config

    def after_agent(self, state, runtime):
        from ..ops_flags import ops_flags_manager

        signals, writes = execution_signals(state)
        updates = {"_review_signals": signals, "_review_write_attempted": writes}
        if ops_flags_manager.get_flags().force_disable_grader:
            return updates
        if not signals or self.config.get("review", {}).get("mode") == "never":
            return updates
        if not state.get("rubric"):
            route = ReviewRoute(decision="review", reason="执行信号升级", checks=["sources", "constraints"])
            rubric = compose_rubric(route, self.config)
            updates.update(rubric=rubric, _harness_rubric_source="auto", **reset_grading(rubric))
        updates["review_decision"] = {**state.get("review_decision", {}), "decision": "review",
                                      "source": "execution", "signals": signals}
        return updates


class SafeRubricMiddleware(RubricMiddleware):
    """安全版独立评审器：当检测到写操作尝试时，使用独立单轮只读评审实例防止修改共享配置并阻断打回重做。"""
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._write_reviewer = RubricMiddleware(**{**kwargs, "max_iterations": 1})

    @hook_config(can_jump_to=["model"])
    def after_agent(self, state, runtime):
        if state.get("_review_write_attempted"):
            return self._write_reviewer.after_agent(state, runtime)
        return super().after_agent(state, runtime)

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(self, state, runtime):
        if state.get("_review_write_attempted"):
            return await self._write_reviewer.aafter_agent(state, runtime)
        return await super().aafter_agent(state, runtime)
