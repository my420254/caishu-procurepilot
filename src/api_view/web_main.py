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

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from .api.chat import router as chat_router
from .api.history import router as history_router
from .auth import UserIdentity, get_auth_secret, get_current_user, is_auth_required, verify_access_token
from .rate_limit import WEB_REQUESTS_TOTAL, web_rate_limiter
from .web_config import close_pg_pool
from ..agent.backends.sandbox_manager import sandbox_manager
from ..agent.config import SANDBOX_MAINTENANCE_INTERVAL_SECONDS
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    web_logger.info("Starting ERP Agent Web Server...")
    stop_event = asyncio.Event()
    maintenance_task = None
    try:
        # 预热失败不阻止 Web 服务启动；首个请求将按需创建托管 Docker 沙箱（不可用时 Fail-Closed）。
        await asyncio.to_thread(sandbox_manager.ensure_warm_pool)
        maintenance_task = asyncio.create_task(
            _sandbox_maintenance(stop_event), name="sandbox-maintenance"
        )
        yield
    finally:
        web_logger.info("Shutting down ERP Agent Web Server...")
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
    title="DeepAgent 智能采购助手",
    description="试验台公开备件采购助手 API。采购服务为 Go，目录为市售减速机、伺服和编码器。",
    version="1.1.0",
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

        try:
            response = await call_next(request)
        except BaseException:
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
                    await web_rate_limiter.release()

            response.body_iterator = _guarded_body_iterator()
            return response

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

# 文件下载目录（图表等生成文件）
DOWNLOAD_DIR = Path(__file__).resolve().parent.parent / "download"
DOWNLOAD_DIR.mkdir(exist_ok=True)


@app.get("/api/auth/me")
async def auth_me(user: UserIdentity = Depends(get_current_user)):
    """返回当前经服务端验证的调用方身份。"""
    return user.model_dump()


@app.get("/api/download/{filename}")
async def download_file(
    filename: str,
    user: UserIdentity = Depends(get_current_user),
):
    """提供生成文件（图表PNG等）的安全 HTTP 下载（需鉴权并严格阻断路径穿越）。"""
    del user
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or Path(filename).name != filename
    ):
        raise HTTPException(status_code=400, detail="非法文件名")

    base_dir = DOWNLOAD_DIR.resolve()
    candidate = DOWNLOAD_DIR / filename
    resolved_target = candidate.resolve()
    if not resolved_target.is_relative_to(base_dir):
        raise HTTPException(status_code=403, detail="禁止越界访问文件")

    if not resolved_target.exists() or not resolved_target.is_file():
        raise HTTPException(status_code=404, detail=f"文件不存在: {filename}")

    return FileResponse(
        path=str(resolved_target),
        filename=filename,
        media_type="application/octet-stream",
    )


@app.get("/")
async def root():
    return {"message": "DeepAgent 智能采购助手 API", "version": "1.1.0"}


@app.get("/healthz")
async def healthz():
    return {"status": "alive"}


@app.get("/readyz")
async def readyz():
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
