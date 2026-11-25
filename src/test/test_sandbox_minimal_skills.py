"""Issue 03 边界测试：隔离报表沙箱仅同步 Skills、零后端源码暴露与严格 Fail-Closed。"""
from __future__ import annotations

import io
import sys
import tarfile
from pathlib import Path

import pytest
from deepagents.backends.sandbox import (
    BaseSandbox,
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class RecordingSandbox(BaseSandbox):
    def __init__(self, fail_upload: bool = False, fail_extract: bool = False):
        self.commands: list[str] = []
        self.uploaded: dict[str, bytes] = {}
        self.fail_upload = fail_upload
        self.fail_extract = fail_extract

    @property
    def id(self) -> str:
        return "rec-sbx"

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        del timeout
        self.commands.append(command)
        if self.fail_extract and "tar -xzf" in command:
            return ExecuteResponse(output="tar: damaged archive", exit_code=2)
        return ExecuteResponse(output="0", exit_code=0)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        if self.fail_upload:
            return [FileUploadResponse(path=p, error="upload denied") for p, _ in files]
        for p, content in files:
            self.uploaded[p] = content
        return [FileUploadResponse(path=p, error=None) for p, _ in files]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return [FileDownloadResponse(path=p, content=None, error="not_found") for p in paths]


def test_bootstrap_sandbox_uploads_only_skills_no_backend_source():
    from src.agent import main_agent

    assert not hasattr(main_agent, "_upload_project_to_sandbox"), (
        "_upload_project_to_sandbox must be removed to prevent leaking backend source"
    )
    assert hasattr(main_agent, "_upload_skills_to_sandbox")

    sbx = RecordingSandbox()
    main_agent.bootstrap_sandbox(sbx)

    # 1. Must never create /workspace/src
    assert not any("/workspace/src" in cmd for cmd in sbx.commands)
    assert any("/workspace/charts" in cmd and "/skills" in cmd for cmd in sbx.commands)

    # 2. Must upload skills archive only
    assert len(sbx.uploaded) == 1
    archive_path, archive_bytes = next(iter(sbx.uploaded.items()))
    assert "skills" in archive_path

    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
        names = [m.name for m in tar.getmembers() if m.isfile()]

    assert len(names) >= 8
    # All SKILL.md files present (8 procurement + main skill-management)
    skill_mds = [n for n in names if n.endswith("SKILL.md")]
    assert len(skill_mds) >= 8

    # Zero backend source or secret files
    forbidden = ("auth.py", "postgres_store.py", "main_agent.py", "web_main.py", ".env")
    for name in names:
        assert not any(f in name for f in forbidden), f"Backend file leaked into sandbox: {name}"
        assert "__pycache__" not in name and not name.endswith(".pyc")


def test_upload_skills_to_sandbox_fails_closed_on_error():
    from src.agent import main_agent

    with pytest.raises(RuntimeError, match="upload"):
        main_agent._upload_skills_to_sandbox(RecordingSandbox(fail_upload=True))

    with pytest.raises(RuntimeError, match="extract"):
        main_agent._upload_skills_to_sandbox(RecordingSandbox(fail_extract=True))
