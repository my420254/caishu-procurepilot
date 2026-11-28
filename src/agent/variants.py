"""多版本 Agent 策略注册表（Variant Registry）：支撑生产级真 A/B 实验与金丝雀灰度。"""
from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .log_utils import agent_logger

DEFAULT_VARIANTS_DIR = Path(__file__).resolve().parent / "variants"


class VariantSpec(BaseModel):
    """一个可独立构建与评测的 Agent 变体规格。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=256)
    prompt_append: str = ""
    review_mode_override: Optional[Literal["auto", "always", "never"]] = None
    review_strategy_override: Optional[Literal["hybrid", "rules"]] = None
    max_review_iterations: Optional[int] = Field(default=None, ge=1, le=5)


BUILTIN_VARIANTS: dict[str, VariantSpec] = {
    "control_v1": VariantSpec(
        name="control_v1",
        description="标准基线版：完整主提示词 + 混合审查路由（hybrid）",
        prompt_append="",
        review_mode_override=None,
        review_strategy_override=None,
        max_review_iterations=None,
    ),
    "canary_v2": VariantSpec(
        name="canary_v2",
        description="金丝雀精简低延迟版：结论先行精炼输出 + 确定性规则优先审查（rules, max_iter=1）",
        prompt_append=(
            "\n\n【交付风格准则（Canary V2）】\n"
            "- 结论先行：首行直接给出明确核查结论或关键数值，再附精简依据表格；\n"
            "- 单跳查询绝不输出冗余铺垫寒暄，严格控制在最小必要篇幅内。"
        ),
        review_mode_override="auto",
        review_strategy_override="rules",
        max_review_iterations=1,
    ),
}


def load_variants_from_dir(directory: Path = DEFAULT_VARIANTS_DIR) -> dict[str, VariantSpec]:
    """合并内置变体与指定目录下所有 *.yaml / *.yml 声明的实验变体。"""
    merged = {k: v.model_copy() for k, v in BUILTIN_VARIANTS.items()}
    if not directory.exists() or not directory.is_dir():
        return merged

    for yml_path in sorted(list(directory.glob("*.yaml")) + list(directory.glob("*.yml"))):
        try:
            raw = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                spec = VariantSpec.model_validate(raw)
                merged[spec.name] = spec
        except Exception as exc:
            agent_logger.warning(f"Failed to load variant YAML {yml_path}: {exc}")
    return merged


def list_variants() -> dict[str, VariantSpec]:
    """返回当前全部可用变体映射。"""
    return load_variants_from_dir()


def get_variant_spec(name: str | None) -> VariantSpec:
    """获取指定名称的变体规格；未知变体名记录告警并安全回退至 control_v1。"""
    target = (name or "control_v1").strip() or "control_v1"
    registry = load_variants_from_dir()
    if target in registry:
        return registry[target]
    agent_logger.warning(f"Unknown variant '{target}', falling back to 'control_v1'")
    return registry["control_v1"]
