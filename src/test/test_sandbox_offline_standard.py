"""生产级断网预打包沙箱标准测试：Dockerfile.sandbox、network_mode=none 与零运行时 pip install。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from deepagents.backends.sandbox import ExecuteResponse

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_sandbox_image_actually_runs_offline_with_prebaked_packages_and_cjk_fonts():
    """实跑断网容器验证 erp-sandbox:latest 已预装科学计算库与中文字体（测真实镜像产物而非搜 Dockerfile 文本）。"""
    import subprocess

    res = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "erp-sandbox:latest",
            "sh",
            "-c",
            "python3 -c 'import matplotlib, pandas, numpy; print(\"PKGS_OK\")' && fc-list :lang=zh",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"Offline sandbox runtime check failed: {res.stderr}"
    assert "PKGS_OK" in res.stdout
    assert res.stdout.strip().count("\n") >= 1, "Expected pre-installed CJK font in fc-list :lang=zh"


def test_sandbox_defaults_to_prebaked_image_and_offline_network(monkeypatch: pytest.MonkeyPatch):
    import importlib
    sandbox_mgr_mod = importlib.import_module("src.agent.backends.sandbox_manager")
    import src.agent.config as config_mod

    monkeypatch.delenv("SANDBOX_IMAGE", raising=False)
    monkeypatch.delenv("SANDBOX_NETWORK_MODE", raising=False)
    with patch("src.agent.config.load_dotenv"):
        importlib.reload(config_mod)
        importlib.reload(sandbox_mgr_mod)
        assert config_mod.SANDBOX_IMAGE == "erp-sandbox:latest"
        assert config_mod.SANDBOX_NETWORK_MODE == "none"
        cfg = sandbox_mgr_mod.SandboxConfig()
        assert cfg.image == "erp-sandbox:latest"
        assert cfg.network_mode == "none"

    importlib.reload(config_mod)
    importlib.reload(sandbox_mgr_mod)


def test_generate_chart_never_runs_pip_install_and_fails_loudly_if_missing():
    from src.agent.tools.chart_generator import generate_chart

    class _FakeChartSandbox:
        def __init__(self, has_pkgs: bool):
            self.has_pkgs = has_pkgs
            self.commands: list[str] = []
            self.files: dict[str, bytes] = {}

        def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
            self.commands.append(command)
            if "import matplotlib" in command:
                if self.has_pkgs:
                    return ExecuteResponse(output="", exit_code=0)
                return ExecuteResponse(output="ModuleNotFoundError: No module named 'matplotlib'", exit_code=1)
            if "_chart_script_" in command:
                return ExecuteResponse(output="OK: /workspace/charts/chart.png", exit_code=0)
            return ExecuteResponse(output="", exit_code=0)

        def write_file(self, path: str, content: str) -> None:
            self.files[path] = content.encode("utf-8")

        def file_exists(self, path: str) -> bool:
            return path.endswith(".png")

        def read_file_bytes(self, path: str) -> bytes:
            return b"\x89PNG\r\n\x1a\nfake-png-bytes"

    payload = json.dumps([{"label": "博世", "value": 100.0}], ensure_ascii=False)

    # 1. Missing packages in offline image -> fail loudly, zero pip install
    sb_missing = _FakeChartSandbox(has_pkgs=False)
    with patch("src.agent.tools.chart_generator.get_sandbox", return_value=sb_missing):
        res = generate_chart.invoke({"chart_type": "bar", "data": payload, "title": "测试"})
        assert all("pip install" not in cmd for cmd in sb_missing.commands)
        assert "Dockerfile.sandbox" in res or "缺少" in res

    # 2. Pre-baked packages present -> generates chart with zero pip install
    sb_ok = _FakeChartSandbox(has_pkgs=True)
    with patch("src.agent.tools.chart_generator.get_sandbox", return_value=sb_ok):
        res_ok = generate_chart.invoke({"chart_type": "bar", "data": payload, "title": "测试"})
        assert all("pip install" not in cmd for cmd in sb_ok.commands)
        assert "图表已生成" in res_ok


def test_create_secure_sandbox_passes_json_seccomp_profile_not_path():
    import importlib
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    sandbox_mgr_mod = importlib.import_module("src.agent.backends.sandbox_manager")

    mock_client = MagicMock()
    mock_client.containers.get.side_effect = __import__("docker").errors.NotFound("none")
    mock_client.containers.run.return_value = SimpleNamespace(id="abc123456789", status="running")

    with (
        patch.object(sandbox_mgr_mod.docker, "from_env", return_value=mock_client),
        patch.object(sandbox_mgr_mod, "CustomOpenSandbox", return_value=MagicMock()),
    ):
        sandbox_mgr_mod.create_secure_sandbox(sandbox_mgr_mod.SandboxConfig(name="test-seccomp", runtimes=[]))

    _, kwargs = mock_client.containers.run.call_args
    assert kwargs["network_mode"] == "none"
    seccomp_opt = next(o for o in kwargs["security_opt"] if o.startswith("seccomp="))
    payload_str = seccomp_opt.split("=", 1)[1]
    assert not payload_str.startswith("/"), "Docker SDK requires seccomp JSON, not host path"
    parsed = json.loads(payload_str)
    assert "syscalls" in parsed
