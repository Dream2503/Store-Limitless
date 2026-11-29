"""Private helpers for the shared on-disk stored-chunk cache."""

from __future__ import annotations

import json
from asyncio import Lock, to_thread
from collections import OrderedDict
from pathlib import Path
from shutil import rmtree, which
from socket import AF_INET, SOCK_DGRAM, socket
from subprocess import Popen, TimeoutExpired, run as subprocess_run
from time import monotonic
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request as URLRequest, build_opener
from core.registration_auth import derive_registration_key

from core.utils import write_log
from core.utils.env import SECRET_KEY

CACHE: OrderedDict[str, tuple[int, float]] = OrderedDict()
CACHE_SIZE: int = 0
CACHE_LOCK: Lock | None = None
# Serializes cache-file creation with an explicit cache clear operation.
CACHE_IO_LOCK: Lock = Lock()


def lock() -> Lock:
    """Return the lazily initialized async lock protecting cache metadata."""

    global CACHE_LOCK

    if CACHE_LOCK is None:
        CACHE_LOCK = Lock()

    return cast("Lock", CACHE_LOCK)


def part_path(cache_dir: Path, fid: str, part: int) -> Path:
    """Build the deterministic on-disk path for one cached file part."""

    if part < 0:
        raise ValueError("Cache part index cannot be negative")

    if not fid or Path(fid).name != fid or fid in {".", ".."}:
        raise ValueError("Invalid file cache identifier")

    return cache_dir / fid / f"part_{part:08d}"


async def update_cache_entry(path: str, size: int | None, cache_limit: int) -> None:
    """Insert, refresh, or remove a cache-index entry and enforce the cache size limit."""

    global CACHE_SIZE

    async with lock():
        old: tuple[int, float] | None = CACHE.pop(path, None)

        if old is not None:
            CACHE_SIZE -= old[0]

        if size is None:
            return

        CACHE[path] = (size, monotonic())
        CACHE_SIZE += size
        await evict(cache_limit)


async def evict(cache_limit: int) -> None:
    """Remove least-recently-used cached parts until the cache fits within its limit."""

    global CACHE_SIZE

    while CACHE_SIZE > cache_limit and CACHE:
        key: str
        size: int
        key, (size, _) = CACHE.popitem(last=False)
        path: Path = Path(key)

        try:
            path.unlink(missing_ok=True)

            try:
                path.parent.rmdir()

            except OSError:
                pass

        finally:
            CACHE_SIZE -= size


async def restore_cache_index(cache_dir: Path, cache_limit: int) -> None:
    """Restore the bounded cache index without deleting reusable on-disk chunks."""

    global CACHE_SIZE

    def scan_cache() -> list[tuple[float, str, int]]:
        """Collect existing cache files in least-recently-used order."""

        entries: list[tuple[float, str, int]] = []
        for path in cache_dir.glob("*/*"):
            try:
                stat_result = path.stat()
            except OSError:
                continue

            if not path.is_file() or stat_result.st_size <= 0:
                continue

            entries.append((stat_result.st_mtime, str(path), stat_result.st_size))

        entries.sort(key=lambda entry: entry[0])
        return entries

    cache_dir.mkdir(parents=True, exist_ok=True)
    entries = await to_thread(scan_cache)

    async with lock():
        CACHE.clear()
        CACHE_SIZE = 0

        for _, path, size in entries:
            CACHE[path] = (size, monotonic())
            CACHE_SIZE += size

        await evict(cache_limit)



async def clear_cache_directory(cache_dir: Path) -> tuple[int, int]:
    """Remove only disposable downloaded chunks and reset the in-memory LRU index."""

    global CACHE_SIZE

    def clear_directory() -> tuple[int, int]:
        files = [path for path in cache_dir.rglob("*") if path.is_file()] if cache_dir.is_dir() else []
        file_count = len(files)
        total_bytes = 0
        for path in files:
            try:
                total_bytes += path.stat().st_size
            except OSError:
                continue

        if cache_dir.exists():
            rmtree(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        return file_count, total_bytes

    # Serialize against active cache writes, then reset the LRU index. This
    # lock is intentionally separate from transfer/session locks and SQLite.
    async with CACHE_IO_LOCK:
        file_count, total_bytes = await to_thread(clear_directory)
        async with lock():
            CACHE.clear()
            CACHE_SIZE = 0

    return file_count, total_bytes


def get_local_ip() -> str:
    """Discover the preferred outbound interface address, falling back offline safely."""

    try:
        with socket(AF_INET, SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return str(sock.getsockname()[0])

    except OSError:
        return "127.0.0.1"


def stop_process(process: Popen[bytes] | Popen[str], timeout: int | float = 5) -> None:
    """Terminate a child process, escalating to kill if graceful shutdown times out."""

    if process.poll() is not None:
        return

    process.terminate()

    try:
        process.wait(timeout=timeout)

    except TimeoutExpired:
        process.kill()
        process.wait()


def ensure_frontend_dependencies(frontend_dir: Path) -> None:
    """Install frontend dependencies when the generated node_modules are absent."""

    package_json: Path = frontend_dir / "package.json"
    package_lock: Path = frontend_dir / "package-lock.json"
    vite_package: Path = frontend_dir / "node_modules" / "vite" / "package.json"

    if not package_json.is_file():
        raise FileNotFoundError(f"Frontend package.json was not found: {package_json}")

    if vite_package.is_file():
        return

    npm: str | None = which("npm")

    if npm is None:
        raise RuntimeError("npm is required to install frontend dependencies. Install Node.js and npm, then restart.")

    command: list[str] = [npm, "ci"] if package_lock.is_file() else [npm, "install"]
    print("Frontend dependencies are missing. Installing them before startup...")
    print(f"Running: {' '.join(command)}")
    subprocess_run(command, cwd=frontend_dir, check=True)

    if not vite_package.is_file():
        raise RuntimeError("Frontend dependency installation finished, but Vite was not found in node_modules.")

    print("Frontend dependencies are ready.")


class _NoRegistrationRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def register_cloudflare_backend_tunnel(api_url: str) -> None:
    """Register the current Quick Tunnel using the derived signing credential."""
    from core.storage import BackEnd

    try:
        request = URLRequest(
            "https://cdn.storelimitless.workers.dev/api/register",
            data=json.dumps({"url": api_url.rstrip("/")}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {derive_registration_key(SECRET_KEY)}",
                "User-Agent": "StoreLimitless-Backend/1.0",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        with build_opener(_NoRegistrationRedirect()).open(request, timeout=15) as response:
            payload = json.loads(response.read(4096))
            if response.status != 200 or not isinstance(payload, dict) or payload.get("registered") is not True:
                raise ValueError("Registry did not confirm registration")
        write_log("INFO", BackEnd, "REGISTER CLOUDFLARE BACKEND TUNNEL", "",
                  "Current Quick Tunnel registered at https://cdn.storelimitless.workers.dev.")
    except HTTPError as exc:
        exc.close()
        write_log("WARNING", BackEnd, "REGISTER CLOUDFLARE BACKEND TUNNEL", "",
                  f"Cloudflare tunnel registration failed (HTTP {exc.code}). Check the derived key and Worker.")
    except (URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
        write_log("WARNING", BackEnd, "REGISTER CLOUDFLARE BACKEND TUNNEL", "",
                  f"Cloudflare tunnel registration failed ({type(exc).__name__}).")
