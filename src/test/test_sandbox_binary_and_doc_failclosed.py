"""TDD suite for Issue 01: CustomOpenSandbox binary I/O (bypassing 100k execute truncation)
and strict Fail-Closed document generation.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.agent.backends.custom_opensandbox import CustomOpenSandbox
from src.agent.backends.sandbox_holder import bind_sandbox, reset_sandbox, set_sandbox
from src.agent.tools import document_generator


class _FakeContainer:
    """In-memory Docker container simulator implementing exec_run with bash & cat."""

    def __init__(self) -> None:
        self.id = "fake-container-id-123456"
        self.status = "running"
        self.files: dict[str, bytes] = {}
        self.last_commands: list[str | list[str]] = []

    def exec_run(self, cmd, demux: bool = True, workdir: str = "/workspace"):
        self.last_commands.append(cmd)
        if isinstance(cmd, list) and cmd and cmd[0] == "cat":
            path = cmd[1]
            if path not in self.files:
                return SimpleNamespace(exit_code=1, output=(b"", f"cat: {path}: No such file or directory".encode()))
            return SimpleNamespace(exit_code=0, output=(self.files[path], b""))

        # Handle bash -c "cd /workspace && ..."
        shell_cmd = cmd[2] if isinstance(cmd, list) and len(cmd) >= 3 and cmd[0] == "bash" else str(cmd)
        if "&& " in shell_cmd:
            shell_cmd = shell_cmd.split("&& ", 1)[1]

        if shell_cmd.startswith("mkdir -p "):
            return SimpleNamespace(exit_code=0, output=(b"", b""))

        if shell_cmd.startswith("base64 "):
            # Simulate base64 command output (which execute() will truncate at 100,000 chars!)
            import base64

            raw_path = shlex.split(shell_cmd)[1]
            if raw_path not in self.files:
                return SimpleNamespace(exit_code=1, output=(b"", b"No such file"))
            encoded = base64.b64encode(self.files[raw_path])
            return SimpleNamespace(exit_code=0, output=(encoded, b""))

        if "base64 -d >" in shell_cmd or "base64 -d >>" in shell_cmd:
            import base64

            # Enforce ARG_MAX-like limit for single echo command (>128KB) to catch non-chunked write_file
            if len(shell_cmd) > 130_000:
                return SimpleNamespace(exit_code=126, output=(b"", b"bash: Argument list too long"))

            append = "base64 -d >>" in shell_cmd
            sep = "base64 -d >>" if append else "base64 -d >"
            left, right = shell_cmd.split(sep, 1)
            target_path = shlex.split(right.strip())[0]
            # left is like: echo '<b64>' |
            b64_part = left.split("|", 1)[0].strip()
            b64_token = shlex.split(b64_part)[1]
            decoded = base64.b64decode(b64_token)
            if append and target_path in self.files:
                self.files[target_path] += decoded
            else:
                self.files[target_path] = decoded
            return SimpleNamespace(exit_code=0, output=(b"", b""))

        if shell_cmd.startswith(": > "):
            target_path = shlex.split(shell_cmd[4:].strip())[0]
            self.files[target_path] = b""
            return SimpleNamespace(exit_code=0, output=(b"", b""))

        if shell_cmd.startswith("test -f "):
            target_path = shlex.split(shell_cmd[8:].strip())[0]
            return SimpleNamespace(exit_code=0 if target_path in self.files else 1, output=(b"", b""))

        return SimpleNamespace(exit_code=0, output=(b"", b""))


def _make_fake_sandbox() -> tuple[CustomOpenSandbox, _FakeContainer]:
    fake_container = _FakeContainer()
    sbx = CustomOpenSandbox.__new__(CustomOpenSandbox)
    sbx._container_name = "erp-sandbox-test"
    sbx._work_dir = "/workspace"
    sbx._default_timeout = 30
    sbx._client = None
    sbx._container = fake_container
    return sbx, fake_container


def test_c_sbx_bin_01_large_binary_roundtrip_bypasses_100k_truncation():
    """C-SBX-BIN-01: 120KB binary PNG + non-UTF-8 bytes must roundtrip without 100k base64 truncation."""
    sbx, fake_container = _make_fake_sandbox()
    # 120KB payload (> 73KB threshold where base64 > 100,000 chars)
    raw_bytes = b"\x89PNG\r\n\x1a\n" + os.urandom(120 * 1024 - 8)
    expected_sha = hashlib.sha256(raw_bytes).hexdigest()

    fake_container.files["/workspace/charts/big_cjk_chart.png"] = raw_bytes

    got_bytes = sbx.read_file_bytes("/workspace/charts/big_cjk_chart.png")
    assert len(got_bytes) == len(raw_bytes)
    assert hashlib.sha256(got_bytes).hexdigest() == expected_sha

    downloads = sbx.download_files(["/workspace/charts/big_cjk_chart.png", "/workspace/charts/missing.png"])
    assert len(downloads) == 2
    assert downloads[0].error is None
    assert downloads[0].content is not None
    assert len(downloads[0].content) == len(raw_bytes)
    assert hashlib.sha256(downloads[0].content).hexdigest() == expected_sha
    assert downloads[1].content is None
    assert downloads[1].error == "file_not_found"


def test_c_sbx_bin_01_chunked_write_file_180kb_avoids_arg_max():
    """C-SBX-BIN-01: 180KB write_file (str & bytes) must chunk cleanly and avoid ARG_MAX."""
    sbx, fake_container = _make_fake_sandbox()
    raw_bytes = b"\x89PNG\r\n\x1a\n" + os.urandom(180 * 1024 - 8)
    sbx.write_file("/workspace/output/large_bin.dat", raw_bytes)
    assert hashlib.sha256(fake_container.files["/workspace/output/large_bin.dat"]).hexdigest() == hashlib.sha256(raw_bytes).hexdigest()

    large_text = ("采购单价测试_中文UTF8_" * 5000)[: 180 * 1024]
    sbx.write_file("/workspace/output/large_text.txt", large_text)
    assert fake_container.files["/workspace/output/large_text.txt"].decode("utf-8") == large_text


def test_c_doc_fc_01_document_generator_fail_closed(tmp_path: Path):
    """C-DOC-FC-01: Without sandbox or on sandbox error, document_generator must fail closed with 0 host writes."""
    fake_dl = tmp_path / "download"
    fake_dl.mkdir(parents=True, exist_ok=True)

    with patch.object(document_generator, "LOCAL_DOWNLOAD_DIR", fake_dl):
        # 1) No sandbox bound
        uid = "test_fc_user"
        set_sandbox(None, uid)
        tok = bind_sandbox(uid)
        try:
            res_str = document_generator.generate_document.invoke({
                "title": "库存预警",
                "content": "测试内容",
                "format": "markdown",
                "filename": "fc_test_1",
            })
            parsed = json.loads(res_str)
            assert parsed["success"] is False
            assert "沙箱" in parsed["error"]
            assert "localhost:8000" not in res_str
            assert list(fake_dl.iterdir()) == []

            tbl_res = document_generator.generate_table_report.invoke({
                "title": "表格",
                "headers": '["编码", "名称"]',
                "rows": '[["CSF-17-80", "谐波减速机"]]',
                "format": "csv",
            })
            tbl_parsed = json.loads(tbl_res)
            assert tbl_parsed["success"] is False
            assert list(fake_dl.iterdir()) == []
        finally:
            reset_sandbox(tok)

        # 2) Sandbox write raises OSError
        sbx, _ = _make_fake_sandbox()
        with patch.object(sbx, "write_file", side_effect=OSError("disk full")):
            set_sandbox(sbx, uid)
            tok2 = bind_sandbox(uid)
            try:
                res_err = document_generator.generate_document.invoke({
                    "title": "异常测试",
                    "content": "hello",
                    "format": "html",
                    "filename": "fc_err",
                })
                parsed_err = json.loads(res_err)
                assert parsed_err["success"] is False
                assert "disk full" in parsed_err["error"]
                assert "localhost:8000" not in res_err
                assert list(fake_dl.iterdir()) == []
            finally:
                reset_sandbox(tok2)
                set_sandbox(None, uid)


def test_c_doc_fc_01_all_5_formats_in_sandbox():
    """All 5 document formats succeed in sandbox without localhost:8000."""
    sbx, fake_container = _make_fake_sandbox()
    uid = "test_doc_5fmt"
    set_sandbox(sbx, uid)
    tok = bind_sandbox(uid)
    try:
        for fmt, ext in [("markdown", "md"), ("html", "html"), ("csv", "csv"), ("json", "json"), ("text", "txt")]:
            content = '[["A", "B"]]' if fmt == "csv" else '{"k": 1}' if fmt == "json" else "正文内容"
            res = document_generator.generate_document.invoke({
                "title": f"测试_{fmt}",
                "content": content,
                "format": fmt,
                "filename": f"doc_{fmt}",
            })
            assert "✅" in res
            assert "localhost:8000" not in res
            assert f"/workspace/output/doc_{fmt}.{ext}" in res
            assert f"/workspace/output/doc_{fmt}.{ext}" in fake_container.files
    finally:
        reset_sandbox(tok)
        set_sandbox(None, uid)
