"""Check the public WebDAV handshake without sending credentials or following redirects."""
from __future__ import annotations

from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(url: str, method: str):
    headers = {"Cache-Control": "no-cache", "Accept": "*/*"}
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
    endpoint = origin.rstrip("/") + "/webdav/"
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


def select_cloud_webdav(tunnel: str) -> tuple[str, str, bool]:
    """Use the current Quick Tunnel directly, even if its probe fails.

    Vercel can challenge authenticated DAV requests even when anonymous
    discovery succeeds. Never choose the CDN as a WebDAV mount endpoint.
    """
    tunnel = tunnel.rstrip("/")
    ready, reason = probe_webdav(tunnel, tunnel)
    return tunnel, reason, ready
