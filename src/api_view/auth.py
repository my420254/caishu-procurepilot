"""FastAPI 入口 HS256 JWT 鉴权与 RBAC 职责分离（SoD）模块。

安全策略与架构意图：
1. 默认 Fail-Closed：``WEB_AUTH_REQUIRED`` 默认开启；若开启鉴权但未配置 ``WEB_AUTH_SECRET``，
   服务端直接返回 503 拒绝放行，绝不降级放通。
2. 纯标准库实现：使用 ``hmac`` + ``hashlib.sha256`` 手工完成 HS256 验签，减少外部加密库依赖面，
   并显式校验 ``alg == "HS256"``（防 ``alg=none`` 绕过）及使用 ``hmac.compare_digest`` 常量时间比对（防时序侧信道攻击）。
3. 零信任入参：路由层完全忽略请求体中伪造的 ``user_id``，仅采信经服务端验签的 ``UserIdentity``。
4. 职责分离（SoD）：订单创建审批（HITL ``approve``）仅允许 ``approver`` 或 ``admin`` 角色执行，
   普通采购员 ``buyer`` 只能撤回/拒绝（``reject``）或补充字段，不能自建自批。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any, Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel

# 支持的 RBAC 角色枚举：buyer（普通采购员）、approver（审批主管）、admin（系统管理员）
RoleType = Literal["buyer", "approver", "admin"]
_VALID_ROLES = frozenset({"buyer", "approver", "admin"})


class UserIdentity(BaseModel):
    """经服务端验签确认的调用方身份模型。

    Attributes:
        user_id: 唯一用户标识（对应 JWT 的 ``sub`` 声明），用于会话归属、沙箱隔离与限流分桶。
        username: 展示用用户名（缺省回退为 ``user_id``）。
        role: RBAC 角色，限定在 ``buyer`` / ``approver`` / ``admin`` 之间。
    """

    user_id: str
    username: str
    role: RoleType = "buyer"


def is_auth_required() -> bool:
    """判断当前是否强制开启 HTTP 接口鉴权。

    默认返回 ``True``（Fail-Closed）；仅当环境变量 ``WEB_AUTH_REQUIRED`` 显式设为
    ``0`` / ``false`` / ``no`` / ``off`` 时才放开本地免登调试模式。
    """
    raw = str(os.getenv("WEB_AUTH_REQUIRED", "true") or "true").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def get_auth_secret() -> str:
    """读取 HS256 JWT 签名密钥（去除首尾空白）。

    每次调用均实时读取 ``WEB_AUTH_SECRET``，以便测试期间通过环境变量覆盖或运行时轮换密钥。
    """
    return str(os.getenv("WEB_AUTH_SECRET", "") or "").strip()


def _b64url_encode(data: bytes) -> str:
    """按 RFC 7515 规范执行无填充（去掉末尾 ``=``）的 Base64URL 编码。"""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    """还原 JWT 片段末尾省略的 ``=`` 填充并执行 Base64URL 解码。"""
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_access_token(
    user_id: str,
    username: str = "用户",
    role: RoleType = "buyer",
    secret: str | None = None,
    ttl_seconds: int = 3600,
) -> str:
    """签发标准 HS256 JWT 访问令牌（仅依赖 Python 标准库）。

    Args:
        user_id: 写入 ``sub`` 声明的唯一用户 ID。
        username: 写入令牌载荷的展示用户名，若为空则回退为 ``user_id``。
        role: 用户角色，必须在 ``_VALID_ROLES`` 集合内，否则抛出 ``ValueError``。
        secret: 可选显式签名密钥；为 ``None`` 时读取环境变量 ``WEB_AUTH_SECRET``。
        ttl_seconds: 令牌有效期（秒），默认 3600 秒；允许传负值用于测试过期场景。

    Returns:
        形如 ``<header>.<payload>.<signature>`` 的标准 JWT 字符串。

    Raises:
        ValueError: 角色不在白名单内或签名密钥为空时抛出。
    """
    if role not in _VALID_ROLES:
        raise ValueError(f"Unsupported role: {role!r}")
    signing_secret = (secret if secret is not None else get_auth_secret()).strip()
    if not signing_secret:
        raise ValueError("WEB_AUTH_SECRET must be configured before signing tokens")
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": str(user_id),
        "username": str(username or user_id),
        "role": role,
        "iat": now,
        "exp": now + int(ttl_seconds),
    }
    # 使用紧凑 JSON 分隔符保证签名输入无多余空白，符合 JWT 规范
    head_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    body_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signing_input = f"{head_b64}.{body_b64}".encode("ascii")
    sig = hmac.new(signing_secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{head_b64}.{body_b64}.{_b64url_encode(sig)}"


def verify_access_token(token: str, secret: str | None = None) -> UserIdentity:
    """校验 HS256 JWT 的结构、签名算法、HMAC 摘要、有效期与身份载荷。

    校验顺序与安全边界：
    1. 未配置密钥直接抛 503（Fail-Closed）；
    2. 严格要求三段式 JWT，禁止缺段或伪造多段；
    3. 强制校验 ``header["alg"] == "HS256"``，阻断 ``alg=none`` 等算法降级攻击；
    4. 使用 ``hmac.compare_digest`` 执行常量时间摘要比对，防止签名逐字节时序探测；
    5. 校验 ``exp`` 为数值且未到期（``time.time() >= float(exp)`` 视为已过期）；
    6. 校验 ``sub`` 非空且 ``role`` 属于合法白名单。

    Args:
        token: 裸 JWT 字符串（不含 ``Bearer `` 前缀）。
        secret: 可选校验密钥；为 ``None`` 时读取 ``WEB_AUTH_SECRET``。

    Returns:
        验签通过的 ``UserIdentity`` 实例。

    Raises:
        HTTPException: 密钥缺失抛 503；令牌格式、算法、签名、有效期或载荷不合法均抛 401。
    """
    signing_secret = (secret if secret is not None else get_auth_secret()).strip()
    if not signing_secret:
        raise HTTPException(status_code=503, detail="WEB_AUTH_SECRET 未配置，拒绝放行")

    parts = str(token or "").strip().split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="无效的访问令牌格式")

    head_b64, body_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(head_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(body_b64).decode("utf-8"))
        actual_sig = _b64url_decode(sig_b64)
    except Exception:
        raise HTTPException(status_code=401, detail="访问令牌解码失败")

    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise HTTPException(status_code=401, detail="不支持的令牌签名算法")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=401, detail="无效的令牌载荷")

    signing_input = f"{head_b64}.{body_b64}".encode("ascii")
    expected_sig = hmac.new(signing_secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    # 常量时间比对签名，避免响应耗时泄露前缀匹配字节数
    if not hmac.compare_digest(actual_sig, expected_sig):
        raise HTTPException(status_code=401, detail="访问令牌签名校验失败")

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or time.time() >= float(exp):
        raise HTTPException(status_code=401, detail="访问令牌已过期")

    user_id = str(payload.get("sub") or "").strip()
    username = str(payload.get("username") or user_id).strip()
    role = str(payload.get("role") or "buyer").strip()
    if not user_id or role not in _VALID_ROLES:
        raise HTTPException(status_code=401, detail="令牌身份或角色无效")

    return UserIdentity(user_id=user_id, username=username, role=role)  # type: ignore[arg-type]


async def get_current_user(request: Request) -> UserIdentity:
    """FastAPI 鉴权依赖：从请求头提取并校验 Bearer JWT。

    当 ``WEB_AUTH_REQUIRED`` 显式关闭时，返回固定本地调试身份 ``default_user``（角色 ``buyer``）；
    开启鉴权时，若缺少密钥则返回 503，缺少或非法的 ``Bearer`` 令牌则返回 401。
    """
    if not is_auth_required():
        return UserIdentity(user_id="default_user", username="开发用户", role="buyer")

    secret = get_auth_secret()
    if not secret:
        raise HTTPException(status_code=503, detail="WEB_AUTH_SECRET 未配置，拒绝放行")

    auth_header = str(request.headers.get("Authorization") or "").strip()
    if not auth_header or not auth_header.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="缺少 Bearer 访问令牌")

    token = auth_header[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="访问令牌为空")

    return verify_access_token(token, secret=secret)


def assert_thread_access(user: UserIdentity, owner_user_id: str | None) -> None:
    """校验历史会话读取与删除的租户归属权。

    Args:
        user: 经鉴权解析出的当前请求身份。
        owner_user_id: 从 PostgreSQL 查询到的会话归属 ``user_id``。

    Raises:
        HTTPException: 会话不存在时抛 404；非本人且非 ``admin`` 角色越权访问时抛 403。
    """
    if not owner_user_id:
        raise HTTPException(status_code=404, detail="会话不存在")
    if owner_user_id != user.user_id and user.role != "admin":
        raise HTTPException(status_code=403, detail="无权访问其他用户的会话")


def assert_resume_permission(
    user: UserIdentity,
    owner_user_id: str | None,
    resume_data: dict[str, Any] | None,
) -> None:
    """校验 HITL 中断恢复请求权限，强制执行职责分离（Separation of Duties）。

    权限规则：
    1. 若会话不存在（``owner_user_id`` 为空），直接返回 404；
    2. 若 ``resume_data["decisions"]`` 中包含任意 ``type == "approve"`` 审批通过动作，
       仅 ``approver`` 或 ``admin`` 放行；普通 ``buyer`` 即使恢复自己的订单会话也会被 403 拦截；
    3. 非批准动作（如 ``reject`` 撤回拒绝、补充订单缺失字段）允许会话所有者本人、``approver`` 或 ``admin`` 执行，
       其他采购员跨租户恢复一律返回 403。
    """
    if not owner_user_id:
        raise HTTPException(status_code=404, detail="会话不存在")

    decisions = resume_data.get("decisions") if isinstance(resume_data, dict) else None
    has_approve = isinstance(decisions, list) and any(
        isinstance(d, dict) and d.get("type") == "approve" for d in decisions
    )
    if has_approve:
        if user.role not in {"approver", "admin"}:
            raise HTTPException(
                status_code=403,
                detail="权限不足：普通采购员不可自行批准订单，需 approver 或 admin 角色",
            )
        return

    if owner_user_id != user.user_id and user.role not in {"approver", "admin"}:
        raise HTTPException(status_code=403, detail="无权恢复其他用户的会话")
