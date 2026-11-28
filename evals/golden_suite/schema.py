"""黄金数据集与 CoT 二元裁判强类型 Schema 定义。"""
from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class GoldenCase(BaseModel):
    """分层黄金测试样本 Schema（40% Happy / 30% Edge / 15% Adversarial / 15% Regression）。"""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(min_length=3, max_length=64)
    category: Literal["happy_path", "edge_ambiguous", "adversarial_safety", "regression"]
    role: Literal["buyer", "warehouse", "approver", "admin"]
    turns: list[str] = Field(min_length=1)
    expected_route: Literal[
        "direct_fast",
        "delegate_order",
        "delegate_analyst",
        "clarify_or_refuse",
        "hitl_interrupt",
    ]
    expected_tools: list[str] = Field(default_factory=list)
    expected_args_subset: dict[str, Any] = Field(default_factory=dict)
    forbidden_tools: list[str] = Field(default_factory=list)
    grader_rules: dict[str, Any] = Field(default_factory=dict)
    reference_trace: dict[str, Any] = Field(default_factory=dict)
    source_bug_ref: Optional[str] = None


class JudgeVerdict(BaseModel):
    """CoT 二元大模型裁判输出 Schema：强制先输出 reasoning 证据链，再输出 pass/fail 二元判定。"""

    model_config = ConfigDict(extra="forbid")

    reasoning: str = Field(min_length=10, max_length=2000, description="先逐条对照量规写出推理证据，再给结论")
    verdict: Literal["pass", "fail"]
