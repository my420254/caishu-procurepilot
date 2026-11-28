"""运行时 Feature Flags 热开关与基于 SHA-256 的会话粘性金丝雀 A/B 分流器。"""
from __future__ import annotations

import hashlib
import threading
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OpsFlagsConfig(BaseModel):
    """运维热开关与灰度分流配置（无需重启服务即可动态生效）。"""

    model_config = ConfigDict(extra="forbid")

    canary_percent: int = Field(default=0, ge=0, le=100)
    baseline_variant: str = Field(default="control_v1", min_length=1, max_length=64)
    candidate_variant: str = Field(default="canary_v2", min_length=1, max_length=64)
    shadow_mode_enabled: bool = False
    shadow_sample_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    force_disable_grader: bool = False
    max_turn_tool_calls: int = Field(default=12, ge=1, le=50)
    salt: str = Field(default="caishu-rollout-v1", min_length=1, max_length=64)


class OpsFlagsManager:
    """线程安全的进程内 + 可选 PG KV 持久化运行时开关管理器。"""

    NAMESPACE = ("ops", "runtime_flags")
    KEY = "current"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._flags = OpsFlagsConfig()
        self._store: Any = None

    def bind_store(self, store: Any) -> None:
        """绑定 PostgresKVStore（可选），并尝试恢复持久化开关。"""
        with self._lock:
            self._store = store
            if store is None:
                return
            try:
                item = store.get(self.NAMESPACE, self.KEY)
                val = getattr(item, "value", None)
                if isinstance(val, dict):
                    self._flags = OpsFlagsConfig.model_validate(val)
            except Exception:
                # 首次启动无记录或测试 Mock store 时保持默认安全配置
                pass

    def get_flags(self) -> OpsFlagsConfig:
        with self._lock:
            return self._flags.model_copy()

    def update_flags(self, patch: dict[str, Any]) -> OpsFlagsConfig:
        with self._lock:
            merged = {**self._flags.model_dump(), **(patch or {})}
            updated = OpsFlagsConfig.model_validate(merged)
            self._flags = updated
            if self._store is not None:
                try:
                    self._store.put(self.NAMESPACE, self.KEY, updated.model_dump())
                except Exception:
                    pass
            return updated.model_copy()

    def reset_flags(self) -> OpsFlagsConfig:
        with self._lock:
            self._flags = OpsFlagsConfig()
            if self._store is not None:
                try:
                    self._store.put(self.NAMESPACE, self.KEY, self._flags.model_dump())
                except Exception:
                    pass
            return self._flags.model_copy()


ops_flags_manager = OpsFlagsManager()


def assign_ab_variant(
    user_id: str,
    thread_id: str = "",
    flags: OpsFlagsConfig | None = None,
) -> dict[str, Any]:
    """基于 user_id（缺失时回退 thread_id）的确定性 SHA-256 会话粘性分桶。"""
    cfg = flags or ops_flags_manager.get_flags()
    sticky_key = (user_id or "").strip() or (thread_id or "").strip() or "anonymous"
    digest = hashlib.sha256(f"{cfg.salt}:{sticky_key}".encode("utf-8")).hexdigest()
    bucket = int(digest[:8], 16) % 100
    is_canary = bucket < cfg.canary_percent
    return {
        "variant": cfg.candidate_variant if is_canary else cfg.baseline_variant,
        "is_canary": is_canary,
        "bucket": bucket,
        "canary_percent": cfg.canary_percent,
    }
