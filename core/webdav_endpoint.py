"""Check the public WebDAV handshake without sending credentials or following redirects."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(url: str, method: str):
    headers = {"Cache-Control": "no-cache", "Accept": "*/*", "User-Agent": "StoreLimitless-WebDAV/1.0"}
    if method == "PROPFIND":
        headers["Depth"] = "0"
    request = Request(url, method=method, headers=headers)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=4) as reply:
            return reply.status, reply.headers
    except HTTPError as error:
        try:
            return error.code, error.headers
        finally:
            error.close()


def probe_webdav(origin: str, expected_upstream: str) -> tuple[bool, str]:
    """Check DAV discovery and an anonymous authentication challenge.

    Reject a redirect and a healthy but different registered backend. No
    credentials or response bodies are logged or transmitted.
    """
    endpoint = origin.rstrip("/") + ("/" if origin.rstrip("/") == CLOUD_WEBDAV_ORIGIN else "/webdav/")
    try:
        status, headers = _request(endpoint, "OPTIONS")
        if status != 200:
            return False, f"OPTIONS HTTP {status}"
        if "1" not in (headers.get("DAV") or "").replace(",", " ").split():
            return False, "OPTIONS missing DAV class 1"
        if headers.get("X-StoreLimitless-WebDAV-Upstream") != expected_upstream.rstrip("/"):
            return False, "OPTIONS did not reach the current backend"
        status, headers = _request(endpoint, "PROPFIND")
        if status != 401 or not (headers.get("WWW-Authenticate") or "").lower().startswith("basic "):
            return False, f"PROPFIND HTTP {status} without expected Basic challenge"
    except (URLError, TimeoutError, OSError, ValueError):
        return False, "connection failed or timed out"
    return True, "OPTIONS and PROPFIND authentication challenge verified"


CLOUD_WEBDAV_ORIGIN = "https://webdav.storelimitless.workers.dev"


def select_cloud_webdav(tunnel: str) -> tuple[str, str, bool]:
    """Advertise the stable DAV endpoint, checking the current upstream."""
    ready, reason = probe_webdav(CLOUD_WEBDAV_ORIGIN, tunnel.rstrip("/"))
    return CLOUD_WEBDAV_ORIGIN, reason, ready


DISCOVERY_URL = "https://cdn.storelimitless.workers.dev/api/current-upstream"


def dav_address(payload: dict) -> str:
    """Derive a safe GNOME DAV URI from the current API origin.

    This is the direct fallback when the stable Worker is unavailable.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("api_url"), str):
        raise ValueError("Missing API tunnel in discovery response")
    parsed = urlsplit(payload["api_url"])
    if (parsed.scheme != "https" or not parsed.hostname
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.trycloudflare\.com", parsed.hostname)
            or parsed.netloc.lower() != parsed.hostname
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("Discovery returned an invalid Quick Tunnel origin")
    return f"davs://{parsed.hostname}/webdav/"


def discover_webdav() -> str:
    request = Request(DISCOVERY_URL, headers={"Accept": "application/json", "Cache-Control": "no-cache", "User-Agent": "StoreLimitless-WebDAV/1.0"})
    with build_opener(_NoRedirect()).open(request, timeout=10) as reply:
        data = reply.read(16385)
    if len(data) > 16384:
        raise ValueError("Discovery response too large")
    return dav_address(json.loads(data))


def cli() -> int:
    parser = argparse.ArgumentParser(description="Resolve the current StoreLimitless WebDAV endpoint through its stable CDN.")
    parser.add_argument("--mount", action="store_true", help="Mount the resolved endpoint using GNOME gio")
    args = parser.parse_args()
    try:
        address = discover_webdav()
        print(address, flush=True)
        if args.mount:
            # GIO asks for credentials itself. No passwords enter the URL,
            # command line, discovery API or shell history.
            return subprocess.run(["gio", "mount", address], check=False).returncode
    except (ValueError, OSError, URLError) as error:
        print(f"WebDAV discovery or mount failed: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
