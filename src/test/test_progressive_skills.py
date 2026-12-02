"""Prompt-boundary and real graph tests for builtin ProgressiveSkills; no external API / Docker required."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from pydantic import Field
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain.agents import create_agent

from src.agent.progressive_skills import (
    SkillCatalog,
    ProgressiveSkillsMiddleware,
    attach_to_subagents,
    SLOT,
    CATALOG_LIMIT,
    DOCUMENT_LIMIT,
)


class RecordingModel(FakeMessagesListChatModel):
    seen: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(messages)
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


class ProgressiveSkillsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / "采购 技能" / "报价"
        self.directory.mkdir(parents=True)
        self.doc = self.directory / "SKILL.md"
        self.doc.write_text(
            "---\nname: quote\ndescription: Compare quotes\n---\nBODY_MARKER\nRead references/cost.txt only if needed.",
            encoding="utf-8",
        )
        (self.directory / "references").mkdir()
        (self.directory / "references/cost.txt").write_text("RESOURCE_MARKER", encoding="utf-8")
        self.catalog = SkillCatalog(self.root, sandbox=True)
        self.id = "builtin/采购 技能/报价/SKILL.md"
        self.tools = {t.name: t for t in self.catalog.tools()}

    def call(self, name, args):
        return json.loads(self.tools[name].invoke(args))

    def test_index_is_metadata_only(self):
        self.assertIn("Compare quotes", self.catalog.index())
        self.assertNotIn("BODY_MARKER", self.catalog.index())
        self.assertNotIn("RESOURCE_MARKER", self.catalog.index())

    def test_selected_instruction_complete_and_resource_lazy(self):
        r = self.call("read_skill", {"skill_id": self.id})
        self.assertTrue(r["complete"])
        self.assertIn("BODY_MARKER", r["content"])
        self.assertNotIn("RESOURCE_MARKER", r["content"])
        self.assertIn("采购 技能", r["execution_path"])
        resource = self.call("read_skill_resource", {"skill_id": self.id, "path": "references/cost.txt"})
        self.assertEqual(resource["content"], "RESOURCE_MARKER")

    def test_pagination_and_invalid_ranges(self):
        a = self.call("read_skill_resource", {"skill_id": self.id, "path": "references/cost.txt", "max_chars": 5})
        b = self.call("read_skill_resource", {"skill_id": self.id, "path": "references/cost.txt", "offset": a["next_offset"]})
        self.assertEqual(a["content"] + b["content"], "RESOURCE_MARKER")
        self.assertFalse(self.call("list_skills", {"offset": -1})["success"])

    def test_paths_traversal_secrets_and_unknown(self):
        for path in ("../SKILL.md", "/etc/passwd", "a//b", "a/./b", "x\\y", "C:/file", ".env", "secret.key", "credentials.json"):
            with self.subTest(path=path):
                self.assertFalse(self.call("read_skill_resource", {"skill_id": self.id, "path": path})["success"])
        self.assertFalse(self.call("read_skill", {"skill_id": "builtin/../secret.md"})["success"])
        self.assertFalse(self.call("read_skill", {"skill_id": "user/my-skill/SKILL.md"})["success"])

    def test_symlink_outside_root(self):
        outside = self.root / "outside.txt"
        outside.write_text("SECRET")
        (self.directory / "escape.txt").symlink_to(outside)
        self.assertFalse(self.call("read_skill_resource", {"skill_id": self.id, "path": "escape.txt"})["success"])

    def test_nested_skill_boundary(self):
        nested = self.directory / "nested"
        nested.mkdir()
        (nested / "SKILL.md").write_text("body")
        self.assertFalse(self.call("read_skill_resource", {"skill_id": self.id, "path": "nested/SKILL.md"})["success"])

    def test_allowed_builtin_skills_whitelist_filters_catalog_and_read(self):
        other_dir = self.root / "采购 技能" / "下单"
        other_dir.mkdir(parents=True)
        (other_dir / "SKILL.md").write_text("---\nname: order\ndescription: Create orders\n---\nORDER_BODY", encoding="utf-8")

        restricted = SkillCatalog(self.root, sandbox=True, allowed_builtin_skills={"quote"})
        self.assertIn("Compare quotes", restricted.index())
        self.assertNotIn("Create orders", restricted.index())
        r_denied = json.loads(
            {t.name: t for t in restricted.tools()}["read_skill"].invoke(
                {"skill_id": "builtin/采购 技能/下单/SKILL.md"}
            )
        )
        self.assertFalse(r_denied["success"])

    def test_large_builtin_catalog_paginates_within_budget(self):
        for i in range(60):
            d = self.root / f"s{i}"
            d.mkdir()
            (d / "SKILL.md").write_text(f"---\nname: skill_{i}\ndescription: desc {i}\n---\nBODY", encoding="utf-8")
        entries = self.catalog.entries()
        self.assertEqual(len(entries), 61)
        self.assertLessEqual(len(self.catalog.index()), CATALOG_LIMIT)
        a = self.call("list_skills", {"limit": 20})
        self.assertEqual(a["total"], 61)
        self.assertEqual(a["next_offset"], 20)

    def test_no_frontmatter_body_leak_and_legacy_files(self):
        self.doc.write_text("BODY_MARKER", encoding="utf-8")
        (self.root / "reference.md").write_text("UNRELATED_BODY")
        (self.root / "legacy.md").write_text("---\nname: old\ndescription: legacy skill\n---\nLEGACY_BODY")
        index = self.catalog.index()
        self.assertNotIn("BODY_MARKER", index)
        self.assertNotIn("UNRELATED_BODY", index)
        self.assertNotIn("LEGACY_BODY", index)
        self.assertIn("legacy skill", index)
        self.assertFalse(self.call("read_skill", {"skill_id": "builtin/reference.md"})["success"])

    def test_oversized_document_fails_not_silent_truncation(self):
        self.doc.write_text("x" * (DOCUMENT_LIMIT + 1))
        self.assertFalse(self.call("read_skill", {"skill_id": self.id})["success"])
        self.assertNotIn(self.id, self.catalog.index())

    def test_middleware_preserves_blocks_and_does_not_accumulate(self):
        request = Mock()
        request.system_message = SystemMessage(
            content=[{"type": "text", "text": "HEADER " + SLOT}, {"type": "text", "text": "OTHER"}]
        )
        request.override.side_effect = lambda **kwargs: kwargs
        middleware = ProgressiveSkillsMiddleware(self.catalog)
        a = middleware.refresh(request)["system_message"]
        b = middleware.refresh(request)["system_message"]
        self.assertEqual(a.content, b.content)
        self.assertIn("OTHER", str(a.content))
        self.assertNotIn("BODY_MARKER", str(a.content))

    def test_real_graph_three_levels(self):
        model = RecordingModel(
            responses=[
                AIMessage(content="", tool_calls=[{"name": "read_skill", "args": {"skill_id": self.id}, "id": "s1"}]),
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "read_skill_resource", "args": {"skill_id": self.id, "path": "references/cost.txt"}, "id": "s2"}
                    ],
                ),
                AIMessage(content="done"),
            ]
        )
        graph = create_agent(
            model=model,
            tools=list(self.tools.values()),
            system_prompt=SLOT,
            middleware=[ProgressiveSkillsMiddleware(self.catalog)],
        )
        graph.invoke({"messages": [HumanMessage(content="use quote skill")]})
        self.assertNotIn("BODY_MARKER", str(model.seen[0]))
        self.assertIn("BODY_MARKER", str(model.seen[1]))
        self.assertNotIn("RESOURCE_MARKER", str(model.seen[1]))
        self.assertIn("RESOURCE_MARKER", str(model.seen[2]))

    def test_async_real_graph(self):
        model = RecordingModel(responses=[AIMessage(content="done")])
        graph = create_agent(
            model=model,
            tools=list(self.tools.values()),
            system_prompt=SLOT,
            middleware=[ProgressiveSkillsMiddleware(self.catalog)],
        )
        result = asyncio.run(graph.ainvoke({"messages": [HumanMessage(content="hello")]}))
        self.assertEqual(result["messages"][-1].content, "done")

    def test_subagent_wiring(self):
        specs = [{"name": "worker", "system_prompt": "work", "tools": []}]
        attach_to_subagents(specs, self.catalog, list(self.tools.values()))
        self.assertIn(SLOT, specs[0]["system_prompt"])
        self.assertEqual(len(specs[0]["tools"]), 3)
        self.assertIsInstance(specs[0]["middleware"][0], ProgressiveSkillsMiddleware)

    def test_real_deepagent_delegation(self):
        from deepagents import create_deep_agent
        from deepagents.backends import StateBackend

        child = RecordingModel(
            responses=[
                AIMessage(content="", tool_calls=[{"name": "read_skill", "args": {"skill_id": self.id}, "id": "read-child"}]),
                AIMessage(content="child done"),
            ]
        )
        parent = RecordingModel(
            responses=[
                AIMessage(
                    content="",
                    tool_calls=[{"name": "task", "args": {"description": "Compare quotes", "subagent_type": "worker"}, "id": "delegate"}],
                ),
                AIMessage(content="done"),
            ]
        )
        specs = [{"name": "worker", "description": "Compare quotes", "system_prompt": "work", "tools": [], "model": child}]
        attach_to_subagents(specs, self.catalog, list(self.tools.values()))
        graph = create_deep_agent(
            model=parent,
            tools=list(self.tools.values()),
            system_prompt=SLOT,
            subagents=specs,
            skills=None,
            backend=StateBackend(),
            middleware=[ProgressiveSkillsMiddleware(self.catalog)],
        )
        result = graph.invoke({"messages": [HumanMessage(content="delegate comparison")]})
        self.assertEqual(result["messages"][-1].content, "done")
        self.assertEqual(len(child.seen), 2)
        self.assertIn("Compare quotes", str(child.seen[0]))
        self.assertNotIn("BODY_MARKER", str(child.seen[0]))
        self.assertIn("BODY_MARKER", str(child.seen[1]))
        self.assertNotIn("BODY_MARKER", str(parent.seen))


if __name__ == "__main__":
    unittest.main()
