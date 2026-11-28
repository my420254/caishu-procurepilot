"""Issue 03 TDD: 清退空壳中间件与收敛 CustomOpenSandbox 二进制写原语测试。"""
from __future__ import annotations

import hashlib
import os
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_hollow_middlewares_deleted_and_not_mounted():
    mw_dir = ROOT / "src" / "agent" / "middlewares"
    assert not (mw_dir / "context_injection.py").exists()
    assert not (mw_dir / "sandbox_breaker.py").exists()

    from src.agent import main_agent

    src_text = Path(main_agent.__file__).read_text(encoding="utf-8")
    assert "ContextInjectionMiddleware" not in src_text
    assert "SandboxCircuitBreakerMiddleware" not in src_text
    assert "WriteIdempotencyMiddleware" in src_text
    assert "ToolLoopGuardMiddleware" in src_text
    assert "SandboxHealthMiddleware" in src_text
    assert "SafeRubricMiddleware" in src_text
    assert "ReviewExecutionGate" in src_text


def test_custom_opensandbox_unified_write_raw_bytes_and_dead_methods_removed():
    from src.agent.backends.custom_opensandbox import CustomOpenSandbox
    from src.agent.backends.sandbox_setup import SandboxConfig, create_secure_sandbox

    assert hasattr(CustomOpenSandbox, "_write_raw_bytes")
    for dead_method in (
        "pip_install",
        "python_exec",
        "go_exec",
        "node_exec",
        "download_file_to_host",
    ):
        assert not hasattr(CustomOpenSandbox, dead_method), f"dead method {dead_method} still exists"

    # Real Docker sandbox roundtrip > 150 KB via write_file and upload_files
    cname = f"erp-sandbox-issue03-{uuid.uuid4().hex[:8]}"
    create_secure_sandbox(SandboxConfig(name=cname))
    box = CustomOpenSandbox(container_name=cname)
    try:
        payload = os.urandom(160 * 1024)
        expected_sha = hashlib.sha256(payload).hexdigest()

        box.write_file("/workspace/bin_write.dat", payload)
        up_res = box.upload_files([("/workspace/bin_upload.dat", payload)])
        assert len(up_res) == 1 and up_res[0].error is None

        dl_res = box.download_files(["/workspace/bin_write.dat", "/workspace/bin_upload.dat"])
        assert len(dl_res) == 2
        for item in dl_res:
            assert item.error is None and item.content is not None
            assert hashlib.sha256(item.content).hexdigest() == expected_sha
    finally:
        box.destroy_container()
