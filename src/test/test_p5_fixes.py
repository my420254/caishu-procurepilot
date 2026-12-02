import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_sandbox_workspace_allows_exec_for_c_extensions():
    from src.agent.backends import sandbox_setup

    captured = {}

    class _FakeDockerContainers:
        def __init__(self):
            self.created = None

        def get(self, _name):
            if self.created is None:
                raise sandbox_setup.docker.errors.NotFound("not found")
            return self.created

        def run(self, **kwargs):
            captured.update(kwargs)
            self.created = SimpleNamespace(
                id="fake",
                status="running",
                exec_run=lambda *a, **k: SimpleNamespace(exit_code=0, output=(b"Python 3.11\n", b"")),
            )
            return self.created

    fake_client = SimpleNamespace(
        containers=_FakeDockerContainers(),
        images=SimpleNamespace(get=lambda *a, **k: None),
        close=lambda: None,
    )
    with patch.object(sandbox_setup.docker, "from_env", return_value=fake_client):
        sandbox_setup.create_secure_sandbox(sandbox_setup.SandboxConfig())
    tmpfs = captured.get("tmpfs") or {}
    assert "/workspace" in tmpfs, f"expected /workspace in tmpfs, got {tmpfs}"
    assert "noexec" not in tmpfs["/workspace"], f"/workspace must allow exec, got {tmpfs['/workspace']}"


def test_hitl_multi_item_order_detail_parsing():
    from src.agent.tools.hitl_tools import parse_supplement_text

    current = {
        "orderDetail": [
            {"partId": 1, "quantity": 10, "unitPrice": 100.0},
            {"partId": 2, "quantity": 5, "unitPrice": 50.0},
        ]
    }
    parsed = parse_supplement_text("物料1 数量30 单价500，物料2 数量15 单价200", current)
    details = parsed["orderDetail"]
    assert len(details) == 2
    assert details[0]["quantity"] == 30 and details[0]["unitPrice"] == 500.0
    assert details[1]["quantity"] == 15 and details[1]["unitPrice"] == 200.0


def test_json_formatter_outputs_valid_json():
    from src.agent.log_utils import JSONFormatter

    fmt = JSONFormatter()
    rec = logging.LogRecord("agent", logging.INFO, __file__, 1, 'hello "world"', (), None)
    parsed = json.loads(fmt.format(rec))
    assert parsed["level"] == "INFO"
    assert parsed["module"] == "agent"
    assert parsed["message"] == 'hello "world"'


def test_web_fetch_strip_html_uses_bs4():
    from src.agent.tools.web_fetch import _strip_html

    raw = "<html><head><script>alert(1)</script><style>body{}</style></head><body><h1>Title</h1><p>Price &amp; Spec</p></body></html>"
    cleaned = _strip_html(raw)
    assert "alert(1)" not in cleaned
    assert "Title" in cleaned and "Price & Spec" in cleaned


def test_skill_catalog_excludes_references_and_unrelated_docs():
    from src.agent.progressive_skills import SkillCatalog

    entries = SkillCatalog(ROOT / "src" / "skills").entries()
    ids = {e["id"] for e in entries}
    assert not any("pdf-image-text-extractor" in i for i in ids)
    assert not any("chart_params" in i for i in ids)
