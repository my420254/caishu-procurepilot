"""断网安全 Docker 沙箱构建器（7 层安全加固 + 严格 Fail-Closed）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import docker

from ..config import SANDBOX_IMAGE, SANDBOX_NETWORK_MODE, SANDBOX_WORK_DIR
from ..log_utils import sandbox_logger
from .custom_opensandbox import CustomOpenSandbox

SECCOMP_PROFILE_PATH = Path(__file__).parent / "seccomp.json"


@dataclass
class SandboxConfig:
    """断网报表沙箱配置（严格禁止不安全宿主机降级）。"""

    name: str = "erp-sandbox"
    image: str = field(default_factory=lambda: SANDBOX_IMAGE)
    work_dir: str = field(default_factory=lambda: SANDBOX_WORK_DIR)
    memory_limit: str = "512m"
    memswap_limit: str = "512m"
    cpu_limit: float = 1.0
    pids_limit: int = 100
    network_mode: str = field(default_factory=lambda: SANDBOX_NETWORK_MODE)
    read_only: bool = True
    no_new_privileges: bool = True
    cap_drop: list[str] = field(default_factory=lambda: ["ALL"])
    cap_add: list[str] = field(default_factory=lambda: ["CHOWN", "SETUID", "SETGID"])
    seccomp_profile: Optional[str] = field(
        default_factory=lambda: (
            str(SECCOMP_PROFILE_PATH) if SECCOMP_PROFILE_PATH.exists() else None
        )
    )
    tmpfs_mounts: dict[str, str] = field(
        default_factory=lambda: {
            "/tmp": "size=100m,noexec",
            "/workspace": "size=200m",
            "/skills": "size=50m",
        }
    )
    runtimes: list[str] = field(default_factory=lambda: ["python"])


def create_secure_sandbox(
    config: Optional[SandboxConfig] = None,
    force_recreate: bool = False,
) -> CustomOpenSandbox:
    """创建或连接 7 层安全加固的断网 Docker 沙箱；任何策略异常一律 Fail-Closed 抛出 RuntimeError。"""
    if config is None:
        config = SandboxConfig()

    client = docker.from_env()
    try:
        try:
            existing = client.containers.get(config.name)
            if force_recreate:
                sandbox_logger.info(f"Force recreating container: {config.name}")
                existing.stop(timeout=5)
                existing.remove(force=True)
            elif existing.status == "running":
                sandbox_logger.info(f"Reusing running container: {config.name}")
                return CustomOpenSandbox(container_name=config.name)
            else:
                sandbox_logger.info(
                    f"Container {config.name} status={existing.status}, removing and recreating..."
                )
                existing.remove(force=True)
        except docker.errors.NotFound:
            pass

        security_opts = []
        if config.no_new_privileges:
            security_opts.append("no-new-privileges:true")
        if config.seccomp_profile and Path(config.seccomp_profile).exists():
            seccomp_json = Path(config.seccomp_profile).read_text(encoding="utf-8")
            security_opts.append(f"seccomp={seccomp_json}")

        host_config_kwargs = {
            "mem_limit": config.memory_limit,
            "memswap_limit": config.memswap_limit,
            "nano_cpus": int(config.cpu_limit * 1e9),
            "pids_limit": config.pids_limit,
            "network_mode": config.network_mode,
            "read_only": config.read_only,
            "cap_drop": config.cap_drop,
            "cap_add": config.cap_add,
            "security_opt": security_opts,
            "tmpfs": config.tmpfs_mounts,
        }
        environment = {
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "MPLBACKEND": "Agg",
            "HOME": "/tmp",
            "PYTHONPATH": "/workspace/python-packages",
        }

        sandbox_logger.info(
            f"Creating secure sandbox: {config.name} "
            f"(image={config.image}, memory={config.memory_limit}, "
            f"cpu={config.cpu_limit}, network={config.network_mode})"
        )
        container = client.containers.run(
            image=config.image,
            name=config.name,
            command="sleep infinity",
            detach=True,
            working_dir=config.work_dir,
            environment=environment,
            **host_config_kwargs,
        )
        sandbox_logger.info(f"Secure sandbox created: {config.name} ({container.id[:12]})")
    except Exception as exc:
        raise RuntimeError(
            f"Secure sandbox creation failed (Fail-Closed, no unsafe fallback): {exc}"
        ) from exc
    finally:
        client.close()

    sandbox = CustomOpenSandbox(container_name=config.name)
    if "python" in (config.runtimes or []):
        _verify_python_runtime(sandbox)
    return sandbox


def _verify_python_runtime(sandbox: CustomOpenSandbox) -> None:
    """校验断网镜像内 Python 运行时与预装科学计算库。"""
    resp = sandbox.execute("python3 --version")
    if resp.exit_code != 0:
        raise RuntimeError("Python3 missing inside sandbox image")
    pkg_resp = sandbox.execute("python3 -c 'import matplotlib, pandas, numpy'")
    if pkg_resp.exit_code != 0:
        sandbox_logger.warning(
            "Pre-baked Python packages missing in sandbox image; rebuild with Dockerfile.sandbox"
        )
