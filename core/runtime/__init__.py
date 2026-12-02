"""Process lifecycle, network discovery and Cloudflare tunnel registration."""
from __future__ import annotations

import json
from pathlib import Path
from shutil import which
from socket import AF_INET, SOCK_DGRAM, socket
from subprocess import Popen, TimeoutExpired, run as subprocess_run
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request as URLRequest, build_opener

from core.registration_auth import derive_registration_key
from core.utils import write_log
from core.utils.process_env import host_process_env
from core.utils.env import SECRET_KEY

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
    subprocess_run(command, cwd=frontend_dir, check=True, env=host_process_env())

    if not vite_package.is_file():
        raise RuntimeError("Frontend dependency installation finished, but Vite was not found in node_modules.")

    print("Frontend dependencies are ready.")


class _NoRegistrationRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def register_cloudflare_backend_tunnel(api_url: str) -> bool:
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
        return True
    except HTTPError as exc:
        exc.close()
        write_log("WARNING", BackEnd, "REGISTER CLOUDFLARE BACKEND TUNNEL", "",
                  f"Cloudflare tunnel registration failed (HTTP {exc.code}). Check the derived key and Worker.")
    except (URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
        write_log("WARNING", BackEnd, "REGISTER CLOUDFLARE BACKEND TUNNEL", "",
                  f"Cloudflare tunnel registration failed ({type(exc).__name__}).")
    return False
