"""运维热开关与在线 A/B 代理指标看板接口（仅限 admin 角色访问）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..auth import UserIdentity, get_current_user
from ..web_config import ensure_agent_tables, get_pg_pool
from ...agent.ops_flags import ops_flags_manager
from ...agent.telemetry import compute_ops_metrics, fetch_telemetry_rows

router = APIRouter(prefix="/api/ops", tags=["ops"])


def _require_admin(user: UserIdentity = Depends(get_current_user)) -> UserIdentity:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可访问运维管控与指标接口")
    return user


class OpsFlagsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    canary_percent: Optional[int] = Field(default=None, ge=0, le=100)
    baseline_variant: Optional[str] = Field(default=None, min_length=1, max_length=64)
    candidate_variant: Optional[str] = Field(default=None, min_length=1, max_length=64)
    shadow_mode_enabled: Optional[bool] = None
    shadow_sample_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    force_disable_grader: Optional[bool] = None
    max_turn_tool_calls: Optional[int] = Field(default=None, ge=1, le=50)


@router.get("/flags")
async def get_ops_flags(user: UserIdentity = Depends(_require_admin)):
    return ops_flags_manager.get_flags().model_dump()


@router.post("/flags")
async def update_ops_flags(payload: OpsFlagsPatch, user: UserIdentity = Depends(_require_admin)):
    patch = payload.model_dump(exclude_none=True)
    updated = ops_flags_manager.update_flags(patch)
    return updated.model_dump()


def _fetch_telemetry_rows_sync(limit: int = 1000) -> list[dict]:
    pool = get_pg_pool()
    ensure_agent_tables(pool)
    return fetch_telemetry_rows(pool, limit=limit)


@router.get("/metrics")
async def get_ops_metrics(limit: int = 1000, user: UserIdentity = Depends(_require_admin)):
    import asyncio
    rows = await asyncio.to_thread(_fetch_telemetry_rows_sync, limit)
    return compute_ops_metrics(rows)
