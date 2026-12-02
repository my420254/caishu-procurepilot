"""Store 命名空间规范（统一挂载在 memories 根前缀下）。

命名空间布局：
    ("memories", <user_id>, "semantic")     用户级稳定事实（偏好、画像）
    ("memories", <user_id>, "episodic")     用户级情节归档（历史执行摘要）
    ("memories", <user_id>, "procedural")   用户级经验/流程规则
    ("memories", <user_id>, "preferences")  用户级结构化偏好字典投影
    ("memories", "org", "policies")         组织级只读策略
"""
from __future__ import annotations

from typing import Optional, Tuple

ROOT = "memories"

SEMANTIC = "semantic"
EPISODIC = "episodic"
PROCEDURAL = "procedural"
PREFERENCES = "preferences"
POLICIES = "policies"

ORG_ID = "org"
PREFERENCES_DOC_KEY = "preferences"


def semantic_ns(user_id: str) -> Tuple[str, str, str]:
    return (ROOT, user_id or "default_user", SEMANTIC)


def episodic_ns(user_id: str) -> Tuple[str, str, str]:
    return (ROOT, user_id or "default_user", EPISODIC)


def procedural_ns(user_id: str) -> Tuple[str, str, str]:
    return (ROOT, user_id or "default_user", PROCEDURAL)


def preferences_ns(user_id: str) -> Tuple[str, str, str]:
    return (ROOT, user_id or "default_user", PREFERENCES)


def org_policies_ns() -> Tuple[str, str, str]:
    return (ROOT, ORG_ID, POLICIES)


def type_ns(user_id: str, memory_type: str) -> Tuple[str, str, str]:
    if memory_type == EPISODIC:
        return episodic_ns(user_id)
    if memory_type == PROCEDURAL:
        return procedural_ns(user_id)
    return semantic_ns(user_id)


def user_namespaces(user_id: str) -> Tuple[Tuple[str, ...], ...]:
    return (semantic_ns(user_id), episodic_ns(user_id), procedural_ns(user_id))


def parse(namespace) -> dict:
    parts = [str(p) for p in (namespace or ())]
    info = {
        "root": parts[0] if parts else "",
        "scope": parts[1] if len(parts) > 1 else "",
        "type": parts[2] if len(parts) > 2 else "",
    }
    info["is_memory"] = info["root"] == ROOT
    info["is_org"] = info["is_memory"] and info["scope"] == ORG_ID
    return info


def user_of(namespace) -> Optional[str]:
    info = parse(namespace)
    if info["is_memory"] and not info["is_org"]:
        return info["scope"] or None
    return None
