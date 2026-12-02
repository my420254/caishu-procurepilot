"""
FastAPI 应用入口
白名单 CORS、入口限流/并发保护、路由注册、健康探针与 Prometheus 指标
"""
import asyncio
import os
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

# 确保项目根目录在 path 中
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from .agent_loader import agent_loader
from .api.chat import router as chat_router
from .api.history import router as history_router
from .api.ops import router as ops_router
from .auth import UserIdentity, create_access_token, get_auth_secret, get_current_user, is_auth_required, verify_access_token
from .rate_limit import WEB_REQUESTS_TOTAL, web_rate_limiter
from .web_config import close_pg_pool, validate_production_env
from ..agent.backends.sandbox_manager import sandbox_manager
from ..agent.config import SANDBOX_MAINTENANCE_INTERVAL_SECONDS, SANDBOX_WARM_POOL_SIZE
from ..agent.env_utils import get_env
from ..agent.log_utils import web_logger


def _load_cors_origins() -> list[str]:
    """加载显式允许的 CORS 源白名单（禁止在开启凭证时使用通配符 *）。"""
    raw = str(
        os.getenv("WEB_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000") or ""
    )
    origins = [item.strip() for item in raw.split(",") if item.strip() and item.strip() != "*"]
    return origins or ["http://localhost:3000"]


def _is_rate_limited_stream_path(method: str, path: str) -> bool:
    if method.upper() != "POST":
        return False
    if path == "/api/chat/stream":
        return True
    return path.startswith("/api/chat/") and path.endswith("/resume")


def _extract_rate_limit_key(request: Request) -> str:
    if not is_auth_required():
        return "user:default_user"
    auth_header = str(request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            try:
                identity = verify_access_token(token)
                return f"user:{identity.user_id}"
            except HTTPException:
                pass
    client_host = request.client.host if request.client else "unknown"
    return f"ip:{client_host}"


async def _sandbox_maintenance(stop_event: asyncio.Event) -> None:
    """后台补齐预热池、回收空闲容器。

    主请求中的 HealthMiddleware 才负责“重建 + Proxy 热替换 + 文件回填”；此处
    绝不直接调用 ``health_check_all``，否则 Agent 仍会持有旧后端引用。
    """
    while not stop_event.is_set():
        try:
            await asyncio.to_thread(sandbox_manager.cleanup_idle_sandboxes)
            await asyncio.to_thread(sandbox_manager.ensure_warm_pool)
        except Exception as exc:
            web_logger.warning(f"Sandbox maintenance iteration failed: {exc}")

        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=SANDBOX_MAINTENANCE_INTERVAL_SECONDS
            )
        except TimeoutError:
            pass


async def prewarm_runtime() -> dict:
    """启动预热 PG 连接池、FastMCP 23 工具缓存与沙箱预热池，压低首轮请求 TTFT。"""
    import time

    enabled = str(os.getenv("ENABLE_STARTUP_PREWARM", "true") or "true").strip().lower() not in {"0", "false", "no"}
    if not enabled:
        return {"skipped": True, "pg_initialized": False, "mcp_tools_cached": 0, "warm_pool_checked": False}

    t0 = time.perf_counter()
    report = {"skipped": False, "pg_initialized": False, "mcp_tools_cached": 0, "warm_pool_checked": False}

    try:
        await agent_loader.initialize()
        report["pg_initialized"] = True
    except Exception as exc:
        web_logger.warning(f"Startup prewarm PG initialize skipped/failed: {exc}")

    try:
        from ..agent.tools.mcp_client import load_mcp_tools

        tools = await load_mcp_tools()
        report["mcp_tools_cached"] = len(tools or [])
    except Exception as exc:
        web_logger.warning(f"Startup prewarm MCP tools skipped/failed: {exc}")

    if SANDBOX_WARM_POOL_SIZE > 0:
        try:
            await asyncio.to_thread(sandbox_manager.ensure_warm_pool)
            report["warm_pool_checked"] = True
        except Exception as exc:
            web_logger.warning(f"Startup prewarm warm pool skipped/failed: {exc}")

    web_logger.info(
        f"Startup prewarm finished in {(time.perf_counter() - t0) * 1000:.1f}ms: {report}"
    )
    return report


class GracefulDrainTracker:
    """滚动更新优雅停机排空追踪器：先将 /readyz 置为 503 摘流，再等待在途 SSE 流自然结束。"""

    def __init__(self) -> None:
        self._draining = False
        self._active = 0
        self._drained_event: asyncio.Event | None = None

    @property
    def is_draining(self) -> bool:
        return self._draining

    @property
    def active_streams(self) -> int:
        return self._active

    def _get_event(self) -> asyncio.Event:
        if self._drained_event is None:
            self._drained_event = asyncio.Event()
            if self._active == 0:
                self._drained_event.set()
        return self._drained_event

    def enter(self) -> None:
        self._active += 1
        if self._drained_event is not None:
            self._drained_event.clear()

    def exit(self) -> None:
        if self._active > 0:
            self._active -= 1
        if self._active == 0 and self._drained_event is not None:
            self._drained_event.set()

    def begin_drain(self) -> None:
        self._draining = True
        ev = self._get_event()
        if self._active == 0:
            ev.set()

    def reset(self) -> None:
        self._draining = False
        self._active = 0
        self._drained_event = None

    async def wait_drained(self, timeout: float = 15.0) -> bool:
        if self._active == 0:
            return True
        ev = self._get_event()
        try:
            await asyncio.wait_for(ev.wait(), timeout=max(0.01, float(timeout)))
            return True
        except TimeoutError:
            return False


drain_tracker = GracefulDrainTracker()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    app_env = validate_production_env()
    web_logger.info(f"Starting CaiShu Web Server (APP_ENV={app_env})...")
    drain_tracker.reset()
    stop_event = asyncio.Event()
    maintenance_task = None
    try:
        await prewarm_runtime()
        maintenance_task = asyncio.create_task(
            _sandbox_maintenance(stop_event), name="sandbox-maintenance"
        )
        yield
    finally:
        web_logger.info("Shutting down CaiShu Web Server: draining active SSE streams...")
        drain_tracker.begin_drain()
        drain_timeout = float(os.getenv("GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS", "15") or "15")
        drained = await drain_tracker.wait_drained(timeout=drain_timeout)
        if not drained:
            web_logger.warning(f"Graceful drain timed out with {drain_tracker.active_streams} active streams")
        stop_event.set()
        if maintenance_task is not None:
            maintenance_task.cancel()
            with suppress(asyncio.CancelledError):
                await maintenance_task
        # 不销毁已认领容器：Manager 会把 user → container 映射持久化，重启后可恢复。
        await close_pg_pool()
        from ..agent.observability import shutdown
        await shutdown()


app = FastAPI(
    title="采枢（CaiShu）— 智能采购协同工作台 API",
    description="连接企业标准 ERP（本地由 erp-go 提供仿真服务）的智能采购协同工作台 API。",
    version="1.2.0",
    lifespan=lifespan,
)

# 仅放行白名单源（避免 allow_origins=["*"] 与 allow_credentials=True 组合风险）
app.add_middleware(
    CORSMiddleware,
    allow_origins=_load_cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)


@app.middleware("http")
async def stream_admission_and_metrics_middleware(request: Request, call_next):
    """入口租户限流、全局流式并发准入与 Prometheus 请求计数。"""
    path = request.url.path
    if _is_rate_limited_stream_path(request.method, path):
        if drain_tracker.is_draining:
            WEB_REQUESTS_TOTAL.labels(method=request.method, path=path, status="503").inc()
            return JSONResponse(
                {"detail": "服务正在滚动更新排空中，请稍后重试", "reason": "server_draining"},
                status_code=503,
            )
        rate_key = _extract_rate_limit_key(request)
        admitted, reason = await web_rate_limiter.acquire(rate_key)
        if not admitted:
            status_code = 503 if reason == "global_concurrency_saturated" else 429
            WEB_REQUESTS_TOTAL.labels(
                method=request.method, path=path, status=str(status_code)
            ).inc()
            return JSONResponse(
                {"detail": "请求过于频繁或并发已满，请稍后重试", "reason": reason},
                status_code=status_code,
            )

        drain_tracker.enter()
        try:
            response = await call_next(request)
        except BaseException:
            drain_tracker.exit()
            await web_rate_limiter.release()
            WEB_REQUESTS_TOTAL.labels(method=request.method, path=path, status="500").inc()
            raise

        WEB_REQUESTS_TOTAL.labels(
            method=request.method, path=path, status=str(response.status_code)
        ).inc()

        body_iterator = getattr(response, "body_iterator", None)
        if body_iterator is not None:
            async def _guarded_body_iterator():
                try:
                    async for chunk in body_iterator:
                        yield chunk
                finally:
                    drain_tracker.exit()
                    await web_rate_limiter.release()

            response.body_iterator = _guarded_body_iterator()
            return response

        drain_tracker.exit()
        await web_rate_limiter.release()
        return response

    response = await call_next(request)
    WEB_REQUESTS_TOTAL.labels(
        method=request.method, path=path, status=str(response.status_code)
    ).inc()
    return response


# 注册路由
app.include_router(chat_router)
app.include_router(history_router)
app.include_router(ops_router)

# 文件下载目录（图表等生成文件）
DOWNLOAD_DIR = Path(__file__).resolve().parent.parent / "download"
DOWNLOAD_DIR.mkdir(exist_ok=True)


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login")
async def auth_login(payload: LoginRequest):
    """通过外部 ERP 认证接口核验员工身份并签发标准 HS256 JWT（严禁跨 Schema 直查 ERP 库）。"""
    username = payload.username.strip()
    if not username or not payload.password:
        raise HTTPException(status_code=400, detail="用户名和密码不能为空")
    secret = get_auth_secret()
    if not secret:
        raise HTTPException(status_code=503, detail="WEB_AUTH_SECRET_UNCONFIGURED")

    erp_base = get_env("ERP_BASE_URL", "http://127.0.0.1:8081").strip() or "http://127.0.0.1:8081"
    erp_url = f"{erp_base.rstrip('/')}/api/auth/login"
    erp_token = get_env("ERP_API_TOKEN", "").strip()
    erp_headers = (
        {"Authorization": erp_token if erp_token.lower().startswith("bearer ") else f"Bearer {erp_token}"}
        if erp_token
        else None
    )
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                erp_url,
                json={"username": username, "password": payload.password},
                headers=erp_headers,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"外部 ERP 认证服务不可达: {exc}") from exc

    body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    biz_code = body.get("code", resp.status_code)
    if resp.status_code == 401 or biz_code == 401:
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if resp.status_code == 403 or biz_code == 403:
        raise HTTPException(status_code=403, detail="账号已被停用")
    if resp.status_code != 200 or biz_code != 200:
        raise HTTPException(status_code=502, detail=f"外部 ERP 认证异常 ({resp.status_code}/{biz_code})")

    user_data = body.get("data")
    if not isinstance(user_data, dict) or not user_data.get("userId") or not user_data.get("role"):
        raise HTTPException(status_code=502, detail="外部 ERP 认证返回载荷缺失关键身份字段")

    user_id = str(user_data["userId"]).strip()
    display_name = str(user_data.get("username") or user_id).strip()
    role = str(user_data["role"]).strip()

    token = create_access_token(user_id=user_id, username=display_name, role=role, secret=secret, ttl_seconds=86400)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"user_id": user_id, "username": display_name, "role": role},
    }


@app.get("/api/auth/me")
async def auth_me(user: UserIdentity = Depends(get_current_user)):
    """返回当前经服务端验证的调用方身份。"""
    return user.model_dump()


@app.get("/api/download/{filename}")
async def download_file(
    filename: str,
    user: UserIdentity = Depends(get_current_user),
):
    """提供生成文件（图表PNG等）的安全 HTTP 下载（需鉴权、按租户子目录隔离并严格阻断路径穿越）。"""
    import re

    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or Path(filename).name != filename
    ):
        raise HTTPException(status_code=400, detail="非法文件名")

    safe_uid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(user.user_id or "default_user").strip()) or "default_user"
    base_dir = DOWNLOAD_DIR.resolve()
    tenant_dir = (DOWNLOAD_DIR / safe_uid).resolve()

    # 优先读取当前登录用户专属隔离目录；仅当用户目录不存在时，兼容根目录下静态普通文件（非软链接逃逸）
    tenant_candidate = (tenant_dir / filename).resolve()
    if not tenant_candidate.is_relative_to(tenant_dir):
        raise HTTPException(status_code=403, detail="禁止越界访问文件")
    if tenant_candidate.exists() and tenant_candidate.is_file():
        resolved_target = tenant_candidate
    else:
        owner_marker = DOWNLOAD_DIR / f".{filename}.owner"
        if owner_marker.exists():
            owner_uid = owner_marker.read_text(encoding="utf-8").strip()
            if owner_uid and owner_uid != safe_uid and user.role != "admin":
                raise HTTPException(status_code=404, detail=f"文件不存在: {filename}")
        root_candidate = (DOWNLOAD_DIR / filename).resolve()
        if not root_candidate.is_relative_to(base_dir):
            raise HTTPException(status_code=403, detail="禁止越界访问文件")
        if not root_candidate.exists() or not root_candidate.is_file():
            raise HTTPException(status_code=404, detail=f"文件不存在: {filename}")
        resolved_target = root_candidate

    return FileResponse(
        path=str(resolved_target),
        filename=filename,
        media_type="application/octet-stream",
    )


@app.get("/")
async def root():
    return {"message": "采枢（CaiShu）— 智能采购协同工作台 API", "version": "1.2.0"}


@app.get("/healthz")
async def healthz():
    return {"status": "alive"}


@app.get("/readyz")
async def readyz():
    if drain_tracker.is_draining:
        return JSONResponse(
            {"status": "draining", "active_streams": drain_tracker.active_streams},
            status_code=503,
        )
    if is_auth_required() and not get_auth_secret():
        return JSONResponse(
            {"status": "not_ready", "reason": "WEB_AUTH_SECRET_UNCONFIGURED"},
            status_code=503,
        )
    return {"status": "ready", "auth_required": is_auth_required()}


@app.get("/health")
async def health():
    return await readyz()


@app.get("/metrics")
async def metrics():
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
