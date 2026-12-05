"""Create and configure the StoreLimitless API application."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.database.redis_server import Redis
from backend.server.routers import auth, public
from core.storage import Database
from core.utils import reset_log_context, sanitize_sensitive_urls, set_log_context, write_log


class RequestFlowLoggingMiddleware:
    """Log HTTP requests without wrapping or buffering streaming responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id: str = uuid4().hex[:12]
        context_token = set_log_context(request_id)
        started_at: float = perf_counter()
        status_code: int = 500
        request_error_logged: bool = False
        method: str = str(scope.get("method", ""))

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Request-ID", request_id)
            await send(message)

        try:
            # Pure ASGI middleware keeps the original StreamingResponse body
            # iterator and disconnect lifecycle intact. BaseHTTPMiddleware's
            # call_next wrapper is unnecessary for request logging and adds an
            # extra stream boundary to large ZIP/media responses.
            await self.app(scope, receive, send_with_request_id)

        except Exception as error:
            route = scope.get("route")
            route_path: str = getattr(route, "path", "<unmatched>")
            safe_error: str = sanitize_sensitive_urls(str(error))[:300]
            write_log(
                "ERROR",
                Database,
                "HTTP",
                "anonymous",
                f"request raised method={method} route={route_path} "
                f"error={type(error).__name__}: {safe_error}",
            )
            request_error_logged = True
            raise

        finally:
            route = scope.get("route")
            route_path = getattr(route, "path", "<unmatched>")
            duration_ms: float = (perf_counter() - started_at) * 1000
            # Include the complete streaming lifetime in request timing. Routine
            # successes stay quiet; failures and slow calls remain visible.
            auth_handled_routes = {
                "/login", "/auth/login", "/register", "/auth/register", "/logout", "/auth/logout",
            }
            should_log: bool = (
                status_code >= 500
                or (status_code in {401, 403} and route_path not in auth_handled_routes)
                or duration_ms >= 1000
            )
            if should_log and not request_error_logged:
                level: str = (
                    "ERROR" if status_code >= 500
                    else "WARNING" if status_code in {401, 403}
                    else "INFO"
                )
                write_log(
                    level,
                    Database,
                    "HTTP",
                    "anonymous",
                    f"request completed method={method} route={route_path} "
                    f"status={status_code} duration_ms={duration_ms:.1f}",
                )
            reset_log_context(context_token)


@asynccontextmanager
async def lifespan(application: FastAPI):
    from core.ingestion.sources import warm_torrent_metadata_discovery, close_torrent_metadata_discovery
    from core.ingestion.queue import start_disk_scheduler, stop_disk_scheduler
    from backend.server.services.upload_state import shutdown_upload_workers

    await start_disk_scheduler()
    try:
        # DHT bootstrap happens on native threads while the server is idle.
        # Android without libtorrent simply skips this optional initialization.
        warm_torrent_metadata_discovery()
    except Exception as error:
        write_log("WARNING", Database, "TORRENT", "server",
                  f"Could not prewarm torrent discovery: {type(error).__name__}")
    try:
        yield
    finally:
        try:
            await shutdown_upload_workers()
        finally:
            try:
                close_torrent_metadata_discovery()
            finally:
                await stop_disk_scheduler()


app: FastAPI = FastAPI(lifespan=lifespan)
app.add_middleware(RequestFlowLoggingMiddleware)

# State-store pressure is recoverable. Return an explicit retryable response
# rather than an uncaught ASGI error. Never claim that an uncommitted request
# succeeded; authentication and unrelated programming errors still fail closed.
# Do not import redis-py in the embedded Android runtime. Read the environment
# directly so an earlier cached core.config import cannot misclassify the platform.
if os.environ.get("STORELIMITLESS_PLATFORM", "").strip().lower() != "android":
    from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError, LockError as RedisLockError

    async def state_store_unavailable(request: Request, error: Exception) -> JSONResponse:
        if not (Redis.is_transient_error(error) or isinstance(error, RedisLockError)):
            raise error
        return JSONResponse(
            {"detail": "Server state temporarily busy; retry the request", "retryable": True},
            status_code=503, headers={"Retry-After": "2"},
        )

    for error_type in (RedisConnectionError, RedisTimeoutError, RedisLockError):
        app.add_exception_handler(error_type, state_store_unavailable)


app.include_router(auth)
app.include_router(public)


@app.get("/health", include_in_schema=False)
async def backend_health() -> dict[str, str]:
    """Unauthenticated readiness probe for hosted-first Android startup."""
    from asyncio import wait_for
    from core.ingestion.queue import disk_scheduler_running

    try:
        if not disk_scheduler_running():
            raise RuntimeError("Disk scheduler not ready")
        if not await wait_for(Redis.redis.ping(), timeout=2):
            raise RuntimeError("State store not ready")
    except Exception:
        raise HTTPException(status_code=503, detail="Backend not ready")
    return {"service": "StoreLimitless", "status": "ok"}
