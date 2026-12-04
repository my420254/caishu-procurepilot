"""
沙箱生命周期管理（Harness 五态模型）

五态流转：
┌─────────┐    认领     ┌─────────┐    持久化    ┌───────────────┐
│  预热池  │ ──────────→ │  已认领  │ ──────────→ │ PostgreSQL缓存 │
│ (WARM)  │             │ (CLAIMED)│             │   (CACHED)    │
└─────────┘             └─────────┘             └───────────────┘
     ↑                       │
     │ 补充预热               │ 故障/超时
     │                       ↓
┌─────────┐             ┌─────────┐
│  新建    │ ←────────── │  销毁    │
│ (CREATE)│   预热池空    │(DESTROY)│
└─────────┘             └─────────┘

设计要点：
- 预热池保持 N 个空闲容器，认领时 < 100ms
- PostgreSQL 持久化 user→container 映射，服务重启不丢失
- 健康检查 + 自动重建故障容器
- 超时回收闲置沙箱（默认 30 分钟）
"""
import threading
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

import docker
from deepagents.backends.sandbox import (
    BaseSandbox,
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)

from .custom_opensandbox import CustomOpenSandbox
from ..config import (
    SANDBOX_IDLE_TIMEOUT_MINUTES,
    SANDBOX_IMAGE,
    SANDBOX_NETWORK_MODE,
    SANDBOX_WARM_POOL_SIZE,
    SANDBOX_WORK_DIR,
)
from ..log_utils import sandbox_logger
from ..observability import measured


# ============================================================
# 7 层安全加固沙箱配置与构建（严格 Fail-Closed）
# ============================================================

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
        resp = sandbox.execute("python3 --version")
        if resp.exit_code != 0:
            raise RuntimeError("Python3 missing inside sandbox image")
        pkg_resp = sandbox.execute("python3 -c 'import matplotlib, pandas, numpy'")
        if pkg_resp.exit_code != 0:
            sandbox_logger.warning(
                "Pre-baked Python packages missing in sandbox image; rebuild with Dockerfile.sandbox"
            )
    return sandbox


# ============================================================
# 请求级沙箱绑定（ContextVar + 租户注册表）
# ============================================================

DEFAULT_USER_ID = "default_user"
_request_sandbox: ContextVar[Any | None] = ContextVar("erp_agent_request_sandbox", default=None)
_sandboxes_by_user: dict[str, Any] = {}
_registry_lock = threading.RLock()


def set_sandbox(sandbox: Any | None, user_id: str = DEFAULT_USER_ID) -> None:
    """注册或移除某位用户的稳定沙箱 Proxy。"""
    with _registry_lock:
        if sandbox is None:
            _sandboxes_by_user.pop(user_id, None)
        else:
            _sandboxes_by_user[user_id] = sandbox


def get_sandbox(user_id: str | None = None) -> Any | None:
    """获取当前请求的沙箱；非请求上下文时可按用户查注册表。"""
    sandbox = _request_sandbox.get()
    if sandbox is not None:
        return sandbox
    with _registry_lock:
        return _sandboxes_by_user.get(user_id or DEFAULT_USER_ID)


def bind_sandbox(user_id: str) -> Token[Any | None]:
    """将某位用户的沙箱绑定到当前协程，返回可在 finally 中复位的 token。"""
    with _registry_lock:
        sandbox = _sandboxes_by_user.get(user_id)
    return _request_sandbox.set(sandbox)


def reset_sandbox(token: Token[Any | None]) -> None:
    """结束请求时恢复上层 ContextVar 值。"""
    _request_sandbox.reset(token)


def has_sandbox(user_id: str | None = None) -> bool:
    """检查当前请求（或指定用户）的沙箱是否可用。"""
    sandbox = get_sandbox(user_id)
    if sandbox is None:
        return False
    try:
        return bool(sandbox.ping())
    except Exception:
        return False


# ============================================================
# 可热替换的沙箱代理
# ============================================================

class SandboxBackendProxy(BaseSandbox):
    """为 DeepAgents 提供稳定的、可热替换的 ``BaseSandbox`` 句柄。"""

    def __init__(self, backend: Optional[BaseSandbox] = None):
        self._backend = backend
        self._lock = threading.RLock()
        self._generation = 0

    @property
    def backend(self) -> BaseSandbox:
        with self._lock:
            if self._backend is None:
                raise RuntimeError("No sandbox backend available")
            return self._backend

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def id(self) -> str:
        return self.backend.id

    @property
    def container_name(self) -> str:
        return str(getattr(self.backend, "container_name", ""))

    @property
    def container_id(self) -> str:
        return str(getattr(self.backend, "container_id", ""))

    def replace_backend(self, new_backend: BaseSandbox) -> None:
        """原子替换底层容器连接，保持 Proxy 对象本身不变。"""
        if new_backend is None:
            raise ValueError("new_backend must not be None")
        with self._lock:
            old_backend = self._backend
            self._backend = new_backend
            self._generation += 1
        if old_backend is not None and old_backend is not new_backend:
            try:
                destroy = getattr(old_backend, "destroy", None)
                if callable(destroy):
                    destroy()
            except Exception as exc:
                sandbox_logger.warning(f"Failed to disconnect old sandbox backend: {exc}")
        sandbox_logger.info(
            f"Sandbox backend hot-swapped (generation={self.generation}, id={getattr(new_backend, 'id', 'unknown')})"
        )

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return self.backend.execute(command, timeout=timeout)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return self.backend.upload_files(files)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return self.backend.download_files(paths)

    def ping(self) -> bool:
        try:
            ping = getattr(self.backend, "ping", None)
            if callable(ping):
                return bool(ping())
            return self.execute("echo ok", timeout=5).exit_code == 0
        except Exception:
            return False

    def destroy(self) -> None:
        try:
            destroy = getattr(self.backend, "destroy", None)
            if callable(destroy):
                destroy()
        except RuntimeError:
            return

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.backend, name)


# ============================================================
# 沙箱状态枚举
# ============================================================

class SandboxState:
    WARM = "warm"           # 预热池中的空闲容器
    CLAIMED = "claimed"     # 已分配给用户
    CACHED = "cached"       # 已持久化到 PostgreSQL
    CREATING = "creating"   # 正在创建中
    DESTROYED = "destroyed" # 已销毁


# ============================================================
# 沙箱元数据
# ============================================================

class SandboxEntry:
    """沙箱条目（跟踪容器的完整生命周期）"""

    def __init__(
        self,
        sandbox: CustomOpenSandbox,
        user_id: str = "",
        state: str = SandboxState.WARM,
    ):
        self.sandbox = sandbox
        self.user_id = user_id
        self.state = state
        self.created_at = datetime.now()
        self.claimed_at: Optional[datetime] = None
        self.last_active_at = datetime.now()
        self.active_runs = 0

    def touch(self):
        """更新活跃时间"""
        self.last_active_at = datetime.now()

    @property
    def container_name(self) -> str:
        return self.sandbox.container_name

    @property
    def container_id(self) -> str:
        return self.sandbox.container_id

    def is_healthy(self) -> bool:
        """检查容器是否健康"""
        return self.sandbox.ping()

    def to_dict(self) -> dict:
        """序列化为字典（用于 PostgreSQL JSONB 存储）"""
        return {
            "container_name": self.container_name,
            "container_id": self.container_id,
            "user_id": self.user_id,
            "state": self.state,
            "created_at": self.created_at.isoformat(),
            "claimed_at": self.claimed_at.isoformat() if self.claimed_at else None,
            "last_active_at": self.last_active_at.isoformat(),
            "active_runs": self.active_runs,
        }


# ============================================================
# 沙箱生命周期管理器
# ============================================================

class SandboxManager:
    """
    沙箱生命周期管理器（Harness 五态模型）

    核心职责：
    1. 预热池管理：保持 N 个空闲容器随时可用
    2. 认领机制：用户请求时从预热池快速分配
    3. PostgreSQL 缓存：持久化 user→container 映射
    4. 自动新建：预热池空时按需创建
    5. 超时回收 + 故障自动重建
    """

    _instance: Optional['SandboxManager'] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(
        self,
        warm_pool_size: Optional[int] = None,
        idle_timeout_minutes: Optional[int] = None,
    ):
        if self._initialized:
            return
        self._initialized = True

        # --- 核心状态 ---
        self._entries: Dict[str, SandboxEntry] = {}   # 容器名 -> SandboxEntry 元数据条目
        self._user_map: Dict[str, str] = {}           # 用户 ID -> 当前绑定容器名
        self._warm_creating = 0                        # 避免并发补池超量创建

        # --- 配置 ---
        self._warm_pool_size = (
            SANDBOX_WARM_POOL_SIZE if warm_pool_size is None else warm_pool_size
        )
        effective_idle_timeout = (
            SANDBOX_IDLE_TIMEOUT_MINUTES
            if idle_timeout_minutes is None
            else idle_timeout_minutes
        )
        self._idle_timeout = timedelta(minutes=effective_idle_timeout)
        self._lock = threading.Lock()

        sandbox_logger.info(
            f"SandboxManager initialized (warm_pool={self._warm_pool_size}, "
            f"idle_timeout={effective_idle_timeout}min)"
        )

    # ============================================================
    # 预热池管理
    # ============================================================

    def ensure_warm_pool(self):
        """确保预热池中有足够的空闲容器"""
        with self._lock:
            warm_count = sum(
                1 for e in self._entries.values()
                if e.state == SandboxState.WARM
            )

            needed = self._warm_pool_size - warm_count - self._warm_creating
            if needed <= 0:
                return
            self._warm_creating += needed

            sandbox_logger.info(f"Warm pool refill: need {needed} more containers")

        # 在锁外创建容器（避免长时间持有锁）
        for i in range(needed):
            try:
                entry = self._create_warm_container()
                with self._lock:
                    self._entries[entry.container_name] = entry
                sandbox_logger.info(
                    f"Warm pool container created: {entry.container_name}"
                )
            except Exception as e:
                sandbox_logger.error(f"Failed to create warm pool container: {e}")
            finally:
                with self._lock:
                    self._warm_creating = max(0, self._warm_creating - 1)

    def _create_warm_container(self) -> SandboxEntry:
        """创建一个预热容器"""
        # 生成唯一容器名
        name = f"erp-sandbox-warm-{uuid.uuid4().hex[:12]}"

        # python:3.11-slim 已带 Python；图表和 Skill 依赖按需安装到
        # /workspace/python-packages，预热阶段不做耗时网络安装。
        config = SandboxConfig(name=name, runtimes=[])
        sandbox = create_secure_sandbox(config)
        sandbox.execute(
            "mkdir -p /workspace /workspace/data /workspace/analysis "
            "/workspace/output /workspace/charts /skills"
        )
        try:
            from ..main_agent import bootstrap_sandbox

            bootstrap_sandbox(sandbox)
            setattr(sandbox, "_bootstrapped", True)
        except Exception as exc:
            sandbox_logger.warning(f"Warm container bootstrap failed ({name}): {exc}")

        return SandboxEntry(sandbox=sandbox, state=SandboxState.WARM)

    # ============================================================
    # 认领机制（用户请求沙箱）
    # ============================================================

    def get_sandbox(self, user_id: str) -> CustomOpenSandbox:
        """
        获取用户的沙箱实例

        优先级：
        1. 已有且健康 → 直接返回
        2. PostgreSQL 有缓存且健康 → 恢复
        3. 预热池有空闲 → 认领
        4. 新建容器
        """
        with self._lock:
            # 1. 检查用户是否已有沙箱
            container_name = self._user_map.get(user_id)
            if container_name and container_name in self._entries:
                entry = self._entries[container_name]
                if entry.is_healthy():
                    entry.touch()
                    sandbox_logger.debug(f"Returning existing sandbox for {user_id}")
                    return entry.sandbox
                else:
                    # 容器故障，清理并重建
                    sandbox_logger.warning(
                        f"Sandbox unhealthy for {user_id}, will rebuild"
                    )
                    self._remove_entry(entry)

        # 2. 服务重启后优先恢复已有容器，避免先认领预热容器导致旧容器孤儿化。
        restored = self._restore_from_postgres(user_id)
        if restored:
            return restored

        # 3. 尝试从预热池认领
        claimed = self._claim_from_warm_pool(user_id)
        if claimed:
            return claimed

        # 4. 新建容器
        sandbox_logger.info(f"No warm/cached sandbox for {user_id}, creating new")
        return self._create_for_user(user_id)

    @measured('sandbox.claim_attempt')
    def _claim_from_warm_pool(self, user_id: str) -> Optional[CustomOpenSandbox]:
        """从预热池中认领一个空闲容器"""
        with self._lock:
            for entry in self._entries.values():
                if entry.state == SandboxState.WARM and entry.is_healthy():
                    # 认领！
                    entry.user_id = user_id
                    entry.state = SandboxState.CLAIMED
                    entry.claimed_at = datetime.now()
                    entry.touch()
                    self._user_map[user_id] = entry.container_name

                    sandbox_logger.info(
                        f"Claimed warm sandbox {entry.container_name} for {user_id}"
                    )

                    # 持久化到 PostgreSQL
                    self._persist_to_postgres(entry)

                    # 补充预热池
                    threading.Thread(
                        target=self.ensure_warm_pool,
                        daemon=True,
                    ).start()

                    return entry.sandbox

        return None

    @measured('sandbox.create')
    def _create_for_user(self, user_id: str) -> CustomOpenSandbox:
        """为用户创建新容器"""
        # 正常 Web 链路由 AgentLoader 串行创建；这里仍做二次检查，防止其他调用方
        # 并发进入 Manager 时各自创建并覆盖同一 user_id 的映射。
        with self._lock:
            current_name = self._user_map.get(user_id)
            current = self._entries.get(current_name) if current_name else None
            if current is not None and current.is_healthy():
                current.touch()
                return current.sandbox

        safe_user_id = "".join(c if c.isalnum() else "_" for c in user_id)
        name = f"erp-sandbox-{safe_user_id}-{uuid.uuid4().hex[:12]}"

        config = SandboxConfig(name=name, runtimes=[])
        sandbox = create_secure_sandbox(config)
        sandbox.execute(
            "mkdir -p /workspace /workspace/data /workspace/analysis "
            "/workspace/output /skills"
        )

        entry = SandboxEntry(
            sandbox=sandbox,
            user_id=user_id,
            state=SandboxState.CLAIMED,
        )
        entry.claimed_at = datetime.now()

        raced_entry = None
        with self._lock:
            current_name = self._user_map.get(user_id)
            current = self._entries.get(current_name) if current_name else None
            if current is not None and current.is_healthy():
                current.touch()
                raced_entry = current
            else:
                self._entries[name] = entry
                self._user_map[user_id] = name

        if raced_entry is not None:
            # 有并发调用已经抢先成功，锁外清理自己刚创建的多余容器。
            try:
                sandbox.destroy_container()
            except Exception:
                pass
            return raced_entry.sandbox

        self._persist_to_postgres(entry)
        sandbox_logger.info(f"New sandbox created for {user_id}: {name}")
        return sandbox

    # ============================================================
    # PostgreSQL 缓存（持久化 user→container 映射）
    # ============================================================

    def _persist_to_postgres(self, entry: SandboxEntry):
        """将沙箱映射持久化到 PostgreSQL"""
        try:
            from psycopg.types.json import Jsonb
            from ...api_view.web_config import ensure_agent_tables, get_pg_pool

            pool = get_pg_pool()
            ensure_agent_tables(pool)
            with pool.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO agent_sandbox_cache (user_id, container_name, payload, updated_at)
                    VALUES (%s, %s, %s, NOW())
                    ON CONFLICT (user_id) DO UPDATE
                    SET container_name = EXCLUDED.container_name,
                        payload = EXCLUDED.payload,
                        updated_at = NOW()
                    """,
                    (entry.user_id, entry.container_name, Jsonb(entry.to_dict())),
                )
            entry.state = SandboxState.CACHED
            sandbox_logger.debug(f"Persisted sandbox cache for {entry.user_id}")
        except Exception as e:
            sandbox_logger.warning(f"Failed to persist sandbox cache: {e}")

    def _restore_from_postgres(self, user_id: str) -> Optional[CustomOpenSandbox]:
        """从 PostgreSQL 恢复沙箱映射"""
        try:
            import docker
            from ...api_view.web_config import ensure_agent_tables, get_pg_pool

            pool = get_pg_pool()
            ensure_agent_tables(pool)
            with pool.connection() as conn:
                row = conn.execute(
                    "SELECT container_name FROM agent_sandbox_cache WHERE user_id = %s",
                    (user_id,),
                ).fetchone()

            if not row:
                return None

            container_name = str(row[0] or "")
            sandbox_logger.info(
                f"Found cached sandbox mapping: {user_id} -> {container_name}"
            )

            # 尝试连接已有容器
            docker_client = docker.from_env()
            try:
                container = docker_client.containers.get(container_name)
                if container.status == "running":
                    sandbox = CustomOpenSandbox(container_name=container_name)
                    entry = SandboxEntry(
                        sandbox=sandbox,
                        user_id=user_id,
                        state=SandboxState.CACHED,
                    )
                    entry.claimed_at = datetime.now()

                    with self._lock:
                        self._entries[container_name] = entry
                        self._user_map[user_id] = container_name

                    sandbox_logger.info(
                        f"Restored sandbox from PostgreSQL cache: {container_name}"
                    )
                    return sandbox
                else:
                    # 容器已停止，清理缓存
                    sandbox_logger.info(
                        f"Cached container not running ({container.status}), cleaning cache"
                    )
                    self._cleanup_postgres_cache(user_id)
            except docker.errors.NotFound:
                sandbox_logger.info(
                    f"Cached container not found, cleaning cache"
                )
                self._cleanup_postgres_cache(user_id)
            finally:
                docker_client.close()

        except Exception as e:
            sandbox_logger.warning(f"Failed to restore from PostgreSQL cache: {e}")

        return None

    def _cleanup_postgres_cache(self, user_id: str):
        """清理 PostgreSQL 中的无效缓存"""
        try:
            from ...api_view.web_config import ensure_agent_tables, get_pg_pool

            pool = get_pg_pool()
            ensure_agent_tables(pool)
            with pool.connection() as conn:
                conn.execute(
                    "DELETE FROM agent_sandbox_cache WHERE user_id = %s",
                    (user_id,),
                )
        except Exception as e:
            sandbox_logger.warning(f"Failed to cleanup PostgreSQL cache: {e}")

    # ============================================================
    # 重建 / 销毁
    # ============================================================

    def rebuild(self, user_id: str = "default_user") -> CustomOpenSandbox:
        """重建用户沙箱（故障恢复）"""
        active_runs = 0
        with self._lock:
            container_name = self._user_map.get(user_id)
            if container_name and container_name in self._entries:
                entry = self._entries[container_name]
                active_runs = entry.active_runs
                self._remove_entry(entry)

        sandbox = self._create_for_user(user_id)
        if active_runs:
            with self._lock:
                replacement = self._entries.get(self._user_map.get(user_id, ""))
                if replacement is not None:
                    replacement.active_runs = active_runs
        return sandbox

    def destroy_user_sandbox(self, user_id: str):
        """销毁用户沙箱"""
        with self._lock:
            container_name = self._user_map.pop(user_id, None)
            if container_name and container_name in self._entries:
                entry = self._entries[container_name]
                self._remove_entry(entry)
                self._cleanup_postgres_cache(user_id)
                sandbox_logger.info(f"Sandbox destroyed for user: {user_id}")

    def destroy_all(self):
        """销毁所有沙箱"""
        with self._lock:
            for entry in list(self._entries.values()):
                try:
                    entry.sandbox.destroy_container()
                except Exception:
                    pass
            self._entries.clear()
            self._user_map.clear()
        sandbox_logger.info("All sandboxes destroyed")

    # ============================================================
    # 超时回收
    # ============================================================

    def cleanup_idle_sandboxes(self):
        """回收超时的空闲沙箱"""
        now = datetime.now()
        with self._lock:
            for entry in list(self._entries.values()):
                if entry.state in (SandboxState.CLAIMED, SandboxState.CACHED):
                    if entry.active_runs > 0:
                        continue
                    idle_time = now - entry.last_active_at
                    if idle_time > self._idle_timeout:
                        sandbox_logger.info(
                            f"Reclaiming idle sandbox: {entry.container_name} "
                            f"(idle {idle_time.total_seconds()/60:.0f}min)"
                        )
                        user_id = entry.user_id
                        self._remove_entry(entry)
                        if user_id:
                            self._user_map.pop(user_id, None)
                            self._cleanup_postgres_cache(user_id)

    # ============================================================
    # 健康检查
    # ============================================================

    def get_active_container(self, user_id: str = "default_user") -> Optional[str]:
        """获取用户当前活跃的容器ID（供健康检查中间件使用）"""
        with self._lock:
            container_name = self._user_map.get(user_id)
            if container_name and container_name in self._entries:
                entry = self._entries[container_name]
                if entry.is_healthy():
                    return entry.container_id
        return None

    def touch(self, user_id: str) -> None:
        """记录某个用户沙箱仍在被使用，供健康检查链路调用。"""
        with self._lock:
            container_name = self._user_map.get(user_id)
            entry = self._entries.get(container_name) if container_name else None
            if entry is not None:
                entry.touch()

    def acquire_lease(self, user_id: str) -> bool:
        """标记正在运行的 Agent 流，防止超时回收误删工作中的容器。"""
        with self._lock:
            container_name = self._user_map.get(user_id)
            entry = self._entries.get(container_name) if container_name else None
            if entry is None:
                return False
            entry.active_runs += 1
            entry.touch()
            return True

    def release_lease(self, user_id: str) -> None:
        """释放运行租约；异常清理路径也不会让计数变为负数。"""
        with self._lock:
            container_name = self._user_map.get(user_id)
            entry = self._entries.get(container_name) if container_name else None
            if entry is not None:
                entry.active_runs = max(0, entry.active_runs - 1)
                entry.touch()

    def health_check_all(self):
        """检查所有沙箱健康状态"""
        with self._lock:
            unhealthy = []
            for name, entry in self._entries.items():
                if not entry.is_healthy():
                    unhealthy.append(entry)

        # 在锁外重建故障容器
        for entry in unhealthy:
            sandbox_logger.warning(
                f"Unhealthy sandbox detected: {entry.container_name} "
                f"(user={entry.user_id})"
            )
            if entry.user_id:
                self.rebuild(entry.user_id)

    # ============================================================
    # 内部工具
    # ============================================================

    def _remove_entry(self, entry: SandboxEntry):
        """移除并销毁一个条目（必须在锁内调用）"""
        try:
            entry.sandbox.destroy_container()
        except Exception:
            pass
        entry.state = SandboxState.DESTROYED
        self._entries.pop(entry.container_name, None)
        if entry.user_id:
            self._user_map.pop(entry.user_id, None)


# ============================================================
# 全局单例
# ============================================================

sandbox_manager = SandboxManager()
