"""Start the StoreLimitless API inside the Android application's Python runtime.

This module intentionally does not call core.main: the desktop entry point
starts Redis, Vite, FTP, Cloudflare Tunnel and desktop bot processes. Android
uses the bundled React assets and a loopback-only FastAPI server instead.
"""

from __future__ import annotations

import asyncio
import os
import threading
import traceback
from pathlib import Path
from typing import Any

_SERVER: Any | None = None
_SERVER_THREAD: threading.Thread | None = None
_STATE = "stopped"
_ERROR = ""
_LOCK = threading.RLock()


def _write_startup_log(data_dir: str, message: str) -> None:
    """Persist Python startup diagnostics in app-private storage."""
    try:
        path = Path(data_dir) / "mobile-startup.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(message.rstrip() + "\n")
    except OSError:
        pass


def _serve(data_dir: str, app_origin: str) -> None:
    """Initialize local runtime dependencies and serve FastAPI on loopback."""
    global _SERVER, _STATE, _ERROR

    try:
        app_data = Path(data_dir).resolve()
        python_home = app_data / "python-home"
        cache_dir = app_data / "cache"
        temp_dir = app_data / "tmp"
        for directory in (app_data, python_home, cache_dir, temp_dir):
            directory.mkdir(parents=True, exist_ok=True)

        os.environ["STORELIMITLESS_PLATFORM"] = "android"
        os.environ["STORELIMITLESS_DATA_DIR"] = str(app_data)
        os.environ["STORELIMITLESS_API_URL"] = "http://127.0.0.1:8000"
        os.environ["HOME"] = str(python_home)
        os.environ["XDG_CACHE_HOME"] = str(cache_dir)
        os.environ["TMPDIR"] = str(temp_dir)

        from fastapi.middleware.cors import CORSMiddleware
        from uvicorn import Config, Server

        from backend.server.app import app
        from backend.database.redis_server import Redis
        from core.data_center import DataCenter

        app.add_middleware(
            CORSMiddleware,
            allow_origins=[app_origin],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=[
                "Content-Range",
                "Accept-Ranges",
                "Content-Length",
                "Content-Disposition",
                "ETag",
            ],
        )

        async def run_server() -> None:
            global _SERVER, _STATE
            await Redis.initialize()
            await DataCenter.initialize_cache()
            config = Config(
                app,
                host="127.0.0.1",
                port=8000,
                log_level="warning",
                access_log=False,
                timeout_graceful_shutdown=5,
            )
            _SERVER = Server(config)
            _STATE = "running"
            await _SERVER.serve()
            await Redis.close()
            _STATE = "stopped"

        asyncio.run(run_server())
    except Exception as error:  # Surface import and platform failures to Logcat and the app data directory.
        with _LOCK:
            _STATE = "failed"
            _ERROR = f"{type(error).__name__}: {error}"
        _write_startup_log(data_dir, traceback.format_exc())


def start(data_dir: str, app_origin: str = "https://appassets.androidplatform.net") -> str:
    """Start the embedded API once and return immediately to the Android UI."""
    global _SERVER_THREAD, _STATE, _ERROR

    with _LOCK:
        if _SERVER_THREAD is not None and _SERVER_THREAD.is_alive():
            return "already-started"

        _STATE = "starting"
        _ERROR = ""
        _SERVER_THREAD = threading.Thread(
            target=_serve,
            args=(data_dir, app_origin),
            name="storelimitless-api",
            daemon=True,
        )
        _SERVER_THREAD.start()

    return "starting"


def status() -> dict[str, str]:
    """Return startup state for diagnostics."""
    with _LOCK:
        return {"state": _STATE, "error": _ERROR}


def stop() -> None:
    """Request a graceful local API shutdown."""
    global _STATE

    server = _SERVER
    if server is not None:
        server.should_exit = True
    else:
        with _LOCK:
            if _STATE == "starting":
                _STATE = "stopped"


def status_text() -> str:
    """Return a compact status string for the native Android startup screen."""
    with _LOCK:
        return f"{_STATE}: {_ERROR}"
