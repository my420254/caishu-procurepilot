"""清退空壳中间件与 CustomOpenSandbox 二进制写原语公共行为测试。"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_hollow_middlewares_deleted_and_active_middlewares_importable():
    """验证已退役的空壳中间件模块不存在，且现役核心中间件均可正常实例化。"""
    assert importlib.util.find_spec("src.agent.middlewares.context_injection") is None
    assert importlib.util.find_spec("src.agent.middlewares.sandbox_breaker") is None

    from src.agent.middlewares.review_gate import ReviewExecutionGate, SafeRubricMiddleware
    from src.agent.middlewares.sandbox_health import SandboxHealthMiddleware
    from src.agent.middlewares.shadow_write_shield import ShadowWriteShieldMiddleware
    from src.agent.middlewares.stock_idempotency import WriteIdempotencyMiddleware
    from src.agent.middlewares.tool_loop_guard import ToolLoopGuardMiddleware

    assert WriteIdempotencyMiddleware().name == "WriteIdempotencyMiddleware"
    assert ToolLoopGuardMiddleware().name == "ToolLoopGuardMiddleware"
    assert ShadowWriteShieldMiddleware().name == "ShadowWriteShieldMiddleware"
    assert SandboxHealthMiddleware is not None
    assert SafeRubricMiddleware is not None
    assert ReviewExecutionGate is not None


def test_custom_opensandbox_binary_roundtrip_and_dead_methods_removed():
    """通过公共接口 write_file / upload_files / download_files 验证 >150KB 二进制无损往返，且危险在线安装方法已移除。"""
    from src.agent.backends.custom_opensandbox import CustomOpenSandbox
    from src.agent.backends.sandbox_setup import SandboxConfig, create_secure_sandbox

    for dead_method in (
        "pip_install",
        "python_exec",
        "go_exec",
        "node_exec",
        "download_file_to_host",
    ):
        assert not hasattr(CustomOpenSandbox, dead_method), f"dead method {dead_method} still exists"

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
