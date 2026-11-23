"""Start the complete Android-local StoreLimitless server pair.

The Android process runs both the existing FastAPI API (127.0.0.1:8000) and
the packaged React frontend (127.0.0.1:5173). It deliberately does not invoke
core.main: desktop-only Vite, Redis, FTP and Cloudflare process management are
not part of the Android runtime.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import traceback
from pathlib import Path
from threading import Thread
from typing import Any

_STATE = "stopped"
_ERROR = ""
_LOCK = threading.RLock()
_SERVER_THREAD: threading.Thread | None = None
_API_SERVER: Any | None = None
_FRONTEND_SERVER: Any | None = None

_ANDROID_DIRECTORY_RENDERER: Any | None = None


def set_android_directory_renderer(renderer: Any | None) -> None:
    """Register the native WebView renderer before the embedded API starts."""
    global _ANDROID_DIRECTORY_RENDERER
    _ANDROID_DIRECTORY_RENDERER = renderer


def get_android_directory_renderer() -> Any:
    """Return the Android WebView bridge used by the Bhadoo directory importer."""
    if _ANDROID_DIRECTORY_RENDERER is None:
        raise RuntimeError(
            "The Android directory renderer is not attached. Reopen StoreLimitless and retry."
        )
    return _ANDROID_DIRECTORY_RENDERER


def _write_startup_log(data_dir: str, message: str, logs_dir: str | None = None) -> None:
    """Persist startup diagnostics in the visible Android/media log directory."""
    try:
        path = Path(logs_dir or os.environ.get("STORELIMITLESS_LOG_DIR") or data_dir) / "mobile-startup.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(message.rstrip() + "\n")
    except OSError:
        pass


def _load_environment(data_dir: str, frontend_dir: str, config_json: str, logs_dir: str) -> None:
    """Apply Android configuration before importing any backend modules."""
    # Android intentionally uses the platform WebView, not Playwright's
    # Windows/Linux/macOS Chromium binaries.
    os.environ["STORELIMITLESS_ANDROID_RUNTIME"] = "1"
    config = json.loads(config_json)
    database_url = str(config.get("DATABASE_URL", "")).strip()
    secret_key = str(config.get("SECRET_KEY", "")).strip()

    if not database_url.startswith(("postgresql://", "postgres://")):
        raise ValueError("DATABASE_URL must be a PostgreSQL connection URL.")
    if len(secret_key) < 32:
        raise ValueError("SECRET_KEY must contain at least 32 characters.")

    discord_token = str(config.get("DISCORD_TOKEN", "")).strip()
    discord_dump_id = str(config.get("DISCORD_FILE_DUMP_ID", "")).strip()
    has_discord = bool(discord_token and discord_dump_id.isdigit() and int(discord_dump_id) > 0)

    telegram_api_id = str(config.get("TELEGRAM_API_ID", "")).strip()
    telegram_api_hash = str(config.get("TELEGRAM_API_HASH", "")).strip()
    telegram_token = str(config.get("TELEGRAM_TOKEN", "")).strip()
    telegram_dump_id = str(config.get("TELEGRAM_FILE_DUMP_ID", "")).strip()
    has_telegram = bool(
        telegram_api_id.isdigit()
        and int(telegram_api_id) > 0
        and telegram_api_hash
        and telegram_token
        and telegram_dump_id.lstrip("-").isdigit()
        and int(telegram_dump_id) != 0
    )
    if not (has_discord or has_telegram):
        raise ValueError("Configure at least one complete Discord or Telegram storage provider.")

    app_data = Path(data_dir).expanduser().resolve()
    logs_path = Path(logs_dir).expanduser().resolve()
    frontend = Path(frontend_dir).expanduser().resolve()
    if not (frontend / "index.html").is_file():
        raise FileNotFoundError(f"Bundled frontend was not installed at {frontend}")

    # Mirror the desktop layout: transfer owns all temporary/cache data,
    # while logs and Telegram session files stay directly under app_data.
    # Dot-prefixed support directories keep the shared folder uncluttered.
    transfer_dir = app_data / "transfer"
    python_home = transfer_dir / ".home"
    cache_dir = transfer_dir / ".cache"
    temp_dir = transfer_dir / ".tmp"
    for directory in (app_data, logs_path, transfer_dir, python_home, cache_dir, temp_dir):
        directory.mkdir(parents=True, exist_ok=True)

    values = {
        "STORELIMITLESS_PLATFORM": "android",
        "STORELIMITLESS_DATA_DIR": str(app_data),
        "STORELIMITLESS_LOG_DIR": str(logs_path),
        # Optional PEM root/intermediate CA downloaded from the database provider.
        # It is only loaded when this file exists in Android/media/<package>/.
        "STORELIMITLESS_POSTGRES_CA_FILE": str(app_data / "postgres-ca.crt"),
        "STORELIMITLESS_FRONTEND_DIR": str(frontend),
        "STORELIMITLESS_API_URL": "http://127.0.0.1:8000",
        "VITE_API_URL": "http://127.0.0.1:8000",
        "HOST": "LOCAL",
        "DATABASE_URL": database_url,
        "SECRET_KEY": secret_key,
        "GOOGLE_API_KEY": str(config.get("GOOGLE_API_KEY", "")).strip(),
        "DISCORD_TOKEN": discord_token,
        "DISCORD_FILE_DUMP_ID": discord_dump_id if has_discord else "0",
        "TELEGRAM_API_ID": telegram_api_id if has_telegram else "0",
        "TELEGRAM_API_HASH": telegram_api_hash,
        "TELEGRAM_TOKEN": telegram_token,
        "TELEGRAM_FILE_DUMP_ID": telegram_dump_id if has_telegram else "0",
        "TELEGRAM_USER_SESSION_STRING": str(config.get("TELEGRAM_USER_SESSION_STRING", "")).strip(),
        "STORELIMITLESS_PROXY_TOKEN": str(config.get("STORELIMITLESS_PROXY_TOKEN", "")).strip(),
        "HOME": str(python_home),
        "XDG_CACHE_HOME": str(cache_dir),
        "TMPDIR": str(temp_dir),
    }
    os.environ.update(values)

    # Chaquopy does not reliably expose Android's system CA store to OpenSSL.
    # Use certifi's Mozilla CA bundle for Python TLS clients (pg8000, requests,
    # urllib3 and default SSL contexts) while keeping certificate verification
    # enabled. Never disable TLS verification to work around missing roots.
    import certifi

    ca_bundle = certifi.where()
    os.environ["SSL_CERT_FILE"] = ca_bundle
    os.environ["REQUESTS_CA_BUNDLE"] = ca_bundle
    os.environ["CURL_CA_BUNDLE"] = ca_bundle

    # Match desktop LOCAL mode: advertise the phone's active LAN address for
    # generated share links, while the WebView itself uses loopback.
    try:
        from core.utils_ import get_local_ip

        local_ip = get_local_ip()
        if local_ip and local_ip != "127.0.0.1":
            os.environ["STORELIMITLESS_API_URL"] = f"http://{local_ip}:8000"
            os.environ["VITE_API_URL"] = f"http://{local_ip}:8000"
    except Exception:
        # Offline devices still run the API through 127.0.0.1.
        pass


def _verify_database() -> None:
    """Check the configured PostgreSQL endpoint before exposing the local API."""
    from backend.database.connection import POOL

    with POOL.connection() as connection:
        result = connection.execute("SELECT 1;").fetchone()
        if result is None:
            raise RuntimeError("PostgreSQL did not return a health-check result.")


def _serve(data_dir: str, frontend_dir: str, config_json: str, logs_dir: str) -> None:
    """Run FastAPI and the static frontend on loopback in one asyncio thread."""
    global _STATE, _ERROR, _API_SERVER, _FRONTEND_SERVER

    try:
        os.environ["STORELIMITLESS_LOG_DIR"] = str(Path(logs_dir).expanduser().resolve())
        Path(logs_dir).expanduser().mkdir(parents=True, exist_ok=True)
        _load_environment(data_dir, frontend_dir, config_json, logs_dir)

        import asyncio
        from fastapi.middleware.cors import CORSMiddleware
        from uvicorn import Config, Server

        from backend.database.redis_server import Redis
        from backend.server.app import app
        from backend.server.frontend import frontend_app
        from core.data_center import DataCenter
        from core.utils.env import (
            DISCORD_FILE_DUMP_ID,
            DISCORD_TOKEN,
            TELEGRAM_API_HASH,
            TELEGRAM_API_ID,
            TELEGRAM_FILE_DUMP_ID,
            TELEGRAM_TOKEN,
        )

        if not any(middleware.cls is CORSMiddleware for middleware in app.user_middleware):
            app.add_middleware(
                CORSMiddleware,
                allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
                allow_origin_regex=(
                    r"^http://(?:localhost|127\.0\.0\.1|"
                    r"10(?:\.\d{1,3}){3}|"
                    r"192\.168(?:\.\d{1,3}){2}|"
                    r"172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}):5173$"
                ),
                allow_credentials=True,
                allow_methods=["*"],
                allow_headers=["*"],
                expose_headers=[
                    "Content-Range",
                    "Accept-Ranges",
                    "Content-Length",
                    "Content-Disposition",
                    "ETag",
                    "X-Request-ID",
                ],
            )

        async def run_servers() -> None:
            global _STATE, _API_SERVER, _FRONTEND_SERVER

            discord_thread: Thread | None = None
            telegram_started = False
            discord_session_started = False
            api_task: asyncio.Task[None] | None = None
            frontend_task: asyncio.Task[None] | None = None

            try:
                await Redis.initialize()
                await asyncio.to_thread(_verify_database)
                await DataCenter.initialize_cache()

                # Provider clients are initialized only when their credentials
                # were supplied. The API and frontend still boot if one provider
                # later becomes temporarily unavailable.
                from core.utils.discord_ import Discord
                from core.utils.telegram_ import Telegram

                if DISCORD_TOKEN and DISCORD_FILE_DUMP_ID:
                    await Discord.initialize_download_session()
                    discord_session_started = True
                    discord_thread = Thread(
                        target=Discord.main,
                        daemon=True,
                        name="storelimitless-discord",
                    )
                    discord_thread.start()

                if TELEGRAM_API_ID and TELEGRAM_API_HASH and TELEGRAM_TOKEN and TELEGRAM_FILE_DUMP_ID:
                    try:
                        await Telegram.main()
                        telegram_started = True
                    except Exception as error:
                        _write_startup_log(
                            data_dir,
                            f"Telegram provider initialization failed: {type(error).__name__}: {error}",
                        )

                api_config = Config(
                    app,
                    host="0.0.0.0",
                    port=8000,
                    log_level="warning",
                    access_log=False,
                    timeout_graceful_shutdown=5,
                    loop="asyncio",
                )
                frontend_config = Config(
                    frontend_app,
                    host="0.0.0.0",
                    port=5173,
                    log_level="warning",
                    access_log=False,
                    timeout_graceful_shutdown=5,
                    loop="asyncio",
                )
                _API_SERVER = Server(api_config)
                _FRONTEND_SERVER = Server(frontend_config)

                api_task = asyncio.create_task(_API_SERVER.serve(), name="storelimitless-local-api")
                frontend_task = asyncio.create_task(_FRONTEND_SERVER.serve(), name="storelimitless-local-frontend")

                # Do not show the React interface until both localhost listeners
                # are actually accepting connections.
                while not (_API_SERVER.started and _FRONTEND_SERVER.started):
                    for task in (api_task, frontend_task):
                        if task.done():
                            await task
                            raise RuntimeError("A localhost server exited before it became ready.")
                    if _API_SERVER.should_exit or _FRONTEND_SERVER.should_exit:
                        raise RuntimeError("A StoreLimitless localhost server stopped during startup.")
                    await asyncio.sleep(0.05)

                with _LOCK:
                    _STATE = "running"
                    _ERROR = ""
                _write_startup_log(
                    data_dir,
                    "StoreLimitless localhost API ready at http://127.0.0.1:8000; "
                    "frontend ready at http://127.0.0.1:5173.",
                    logs_dir,
                )

                done, _ = await asyncio.wait(
                    {api_task, frontend_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in done:
                    await task
                raise RuntimeError("A StoreLimitless localhost server stopped unexpectedly.")

            finally:
                if _API_SERVER is not None:
                    _API_SERVER.should_exit = True
                if _FRONTEND_SERVER is not None:
                    _FRONTEND_SERVER.should_exit = True

                tasks = [task for task in (api_task, frontend_task) if task is not None]
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)

                from core.utils.discord_ import Discord
                from core.utils.telegram_ import Telegram

                if discord_session_started:
                    try:
                        await asyncio.wait_for(Discord.close_download_session(), timeout=5)
                    except Exception:
                        pass

                if discord_thread is not None:
                    try:
                        await asyncio.wait_for(Discord.shutdown(), timeout=5)
                    except Exception:
                        pass
                    discord_thread.join(timeout=3)

                if telegram_started:
                    try:
                        await asyncio.wait_for(Telegram.exit(), timeout=5)
                    except Exception:
                        pass

                try:
                    await asyncio.wait_for(Redis.close(), timeout=3)
                except Exception:
                    pass

                _API_SERVER = None
                _FRONTEND_SERVER = None
                with _LOCK:
                    if _STATE == "running":
                        _STATE = "stopped"

        asyncio.run(run_servers())

    except Exception as error:
        detail = f"{type(error).__name__}: {error}"
        with _LOCK:
            _STATE = "failed"
            _ERROR = detail
        _write_startup_log(data_dir, traceback.format_exc(), logs_dir)


def start(data_dir: str, frontend_dir: str, config_json: str, logs_dir: str | None = None) -> str:
    """Start the embedded local servers once and return immediately."""
    global _SERVER_THREAD, _STATE, _ERROR

    with _LOCK:
        if _SERVER_THREAD is not None and _SERVER_THREAD.is_alive():
            if _STATE in {"starting", "running"}:
                return "already-started"
            if _STATE == "failed":
                raise RuntimeError(_ERROR)

        _STATE = "starting"
        _ERROR = ""
        resolved_logs_dir = logs_dir or str(Path(data_dir) / "logs")
        _SERVER_THREAD = threading.Thread(
            target=_serve,
            args=(data_dir, frontend_dir, config_json, resolved_logs_dir),
            name="storelimitless-local-servers",
            daemon=True,
        )
        _SERVER_THREAD.start()

    return "starting"


def status_text() -> str:
    """Return one simple state string for the Kotlin startup screen."""
    with _LOCK:
        return f"{_STATE}: {_ERROR}"


def stop() -> None:
    """Request graceful shutdown of both localhost servers."""
    global _STATE

    if _API_SERVER is not None:
        _API_SERVER.should_exit = True
    if _FRONTEND_SERVER is not None:
        _FRONTEND_SERVER.should_exit = True
    with _LOCK:
        if _STATE == "starting":
            _STATE = "stopping"
