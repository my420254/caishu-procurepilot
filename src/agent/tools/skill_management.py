"""用户自定义 Skill 的发现工具。"""
from __future__ import annotations

from pathlib import Path
from langchain_core.tools import tool

from ..progressive_skills import SkillCatalog
from ..runtime_context import get_current_store, get_current_user_id

_BUILTIN_SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"


@tool
def list_user_skills() -> str:
    """列出当前用户已安装、会在沙箱重建后自动恢复的自定义 Skills。

    当用户要求使用、查看或确认已安装的自定义 Skill 时，先调用此工具；返回的
    Skill 位于 ``/skills/custom/<skill_name>/``，可再读取其中的 ``SKILL.md``。
    """
    store = get_current_store()
    if store is None:
        return "当前没有可用的持久化 Store，无法列出用户自定义 Skills。"

    user_id = get_current_user_id()
    try:
        catalog = SkillCatalog(_BUILTIN_SKILLS_DIR, store=store, user_id=user_id)
        entries, _ = catalog.entries()
    except Exception as exc:
        return f"读取用户自定义 Skills 失败: {exc}"

    custom_entries = [e for e in entries if str(e.get("id", "")).startswith("user/")]
    if not custom_entries:
        return "当前用户还没有持久化的自定义 Skills。"

    lines = [
        f"- {e['name']}: {e.get('description') or '自定义技能'}，路径 /skills/custom/{e['name']}/"
        for e in sorted(custom_entries, key=lambda x: x["name"])
    ]
    return "当前用户可用的自定义 Skills：\n" + "\n".join(lines)
