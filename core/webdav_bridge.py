"""Loopback WebDAV mount bridge: split PUT before the HTTP tunnel.

No Worker is in the data path. Credentials are forwarded per request only;
the bridge never writes local payloads or credentials to disk.
"""
from __future__ import annotations

import http.client
import json
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit
from pathlib import Path

CHUNK_SIZE = 8 * 1024 * 1024
NC_REQUEST_LIMIT = 16 * 1024 * 1024
NC_PREFIX = "/remote.php/dav/"
DAV_METHODS = ("OPTIONS", "PROPFIND", "GET", "HEAD", "PUT", "MKCOL", "DELETE", "MOVE", "COPY", "PROPPATCH", "PATCH")
REQUEST_HEADERS = {"authorization", "depth", "destination", "overwrite", "if-match", "if-none-match",
                   "if-modified-since", "if-unmodified-since", "if-range", "range", "content-type",
                   "content-range", "if", "lock-token", "user-agent", "accept", "oc-total-length", "x-oc-mtime", "oc-checksum", "x-recalculate-hash"}
HOP_HEADERS = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
               "te", "trailer", "transfer-encoding", "upgrade", "server", "date"}


class BridgeError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def validated_upstream(upstream):
    parsed = urlsplit(upstream)
    if (parsed.scheme != "https" or not parsed.hostname
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.trycloudflare\.com", parsed.hostname)
            or parsed.netloc != parsed.hostname or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment):
        raise ValueError("Invalid Quick Tunnel origin")
    return parsed.hostname


class DAVBridge(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, host, port, upstream, resolver=None, refresh_seconds=60):
        if host != "127.0.0.1":
            raise ValueError("DAV bridge must be loopback-only")
        self.upstream = validated_upstream(upstream)
        self.resolver = resolver
        self.refresh_seconds = refresh_seconds
        self.next_refresh = time.monotonic() + refresh_seconds
        self.discovery_failed = False
        self.upstream_lock = threading.Lock()
        self.nc_pins = {}
        self.slots = threading.BoundedSemaphore(4)
        super().__init__((host, port), Handler)

    def resolve_upstream(self):
        # Resolve once per interval, not once per file/chunk. Pin each
        # operation to one origin so upload sessions never cross backends.
        with self.upstream_lock:
            if self.resolver is not None and time.monotonic() >= self.next_refresh:
                try:
                    self.upstream = validated_upstream(self.resolver())
                except (OSError, ValueError):
                    self.discovery_failed = True
                    self.next_refresh = time.monotonic() + 5
                    raise BridgeError(503, "StoreLimitless backend discovery unavailable")
                self.discovery_failed = False
                self.next_refresh = time.monotonic() + self.refresh_seconds
            if self.discovery_failed:
                raise BridgeError(503, "StoreLimitless backend discovery unavailable")
            return self.upstream

    def invalidate_upstream(self, origin):
        with self.upstream_lock:
            if self.resolver is not None and self.upstream == origin:
                self.next_refresh = 0

    def select_operation_upstream(self, method, path):
        # Rclone's separate PUT and MOVE requests belong to the same upload
        # directory. A registry change must not redirect them mid-session.
        match = re.fullmatch(r"(/remote\.php/dav/uploads/[^/]+/[^/]+)(?:/(.*))?", path)
        if match is not None and method in {"PUT", "MOVE"}:
            key = match.group(1)
            with self.upstream_lock:
                pin = self.nc_pins.get(key)
                if pin is None or pin[1] <= time.monotonic():
                    self.nc_pins.pop(key, None)
                    raise BridgeError(409, "Upload session expired; retry the file")
                self.nc_pins[key] = (pin[0], time.monotonic() + 3600)
                return pin[0]
        return self.resolve_upstream()

    def record_nc_result(self, method, path, upstream, status):
        match = re.fullmatch(r"(/remote\.php/dav/uploads/[^/]+/[^/]+)/?", path)
        if match is None:
            return
        key = match.group(1)
        with self.upstream_lock:
            if method == "MKCOL" and 200 <= status < 300:
                now = time.monotonic()
                self.nc_pins = {k: v for k, v in self.nc_pins.items() if v[1] > now}
                if len(self.nc_pins) >= 4096:
                    self.nc_pins.pop(min(self.nc_pins, key=lambda k: self.nc_pins[k][1]), None)
                self.nc_pins[key] = (upstream, now + 3600)
            elif method == "DELETE" and (200 <= status < 300 or status == 404):
                self.nc_pins.pop(key, None)

    @property
    def address(self):
        return f"dav://127.0.0.1:{self.server_port}/webdav/"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        # Filenames and authentication information never enter bridge logs.
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(180)

    def _validate(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            raise BridgeError(403, "Invalid bridge host")
        if self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise BridgeError(403, "Browser cross-origin access is not permitted")
        parsed = urlsplit(self.path)
        allowed_path = parsed.path.startswith("/webdav/") or re.fullmatch(r"/remote\.php/dav/(?:files|uploads)/[^/]+(?:/.*)?", parsed.path)
        if parsed.scheme or parsed.netloc or parsed.fragment or parsed.query or not allowed_path:
            raise BridgeError(404, "Use the configured DAV endpoint")
        if self.command == "PATCH" and not parsed.path.startswith(NC_PREFIX + "files/"):
            raise BridgeError(405, "PATCH is only supported for Rclone file checksums")
        return parsed.path

    def _length(self):
        values = self.headers.get_all("Content-Length") or []
        enc = self.headers.get("Transfer-Encoding")
        if enc:
            if values or enc.strip().lower() != "chunked":
                raise BridgeError(400, "Unsupported request framing")
            return None
        if not values:
            return 0
        if len(values) != 1 or not re.fullmatch(r"[0-9]{1,19}", values[0]):
            raise BridgeError(400, "Invalid Content-Length")
        return int(values[0])

    def _read_exact(self, size):
        data = self.rfile.read(size)
        if len(data) != size:
            raise BridgeError(400, "Incomplete upload")
        return data

    def _body(self, length):
        if length is not None:
            remaining = length
            while remaining:
                data = self._read_exact(min(remaining, CHUNK_SIZE))
                remaining -= len(data)
                yield data
            return
        while True:
            line = self.rfile.readline(1025)
            if not line.endswith(b"\r\n") or len(line) > 1024:
                raise BridgeError(400, "Invalid chunk header")
            token = line[:-2].split(b";", 1)[0]
            if not re.fullmatch(rb"[0-9a-fA-F]{1,16}", token):
                raise BridgeError(400, "Invalid chunk header")
            remaining = int(token, 16)
            if remaining == 0:
                # Consume bounded HTTP trailers.
                for _ in range(64):
                    trailer = self.rfile.readline(8193)
                    if trailer == b"\r\n":
                        return
                    if not trailer.endswith(b"\r\n") or len(trailer) > 8192:
                        break
                raise BridgeError(400, "Invalid chunk trailers")
            while remaining:
                data = self._read_exact(min(remaining, CHUNK_SIZE))
                remaining -= len(data)
                yield data
            if self._read_exact(2) != b"\r\n":
                raise BridgeError(400, "Invalid chunk delimiter")

    def _headers(self):
        result = {k: v for k, v in self.headers.items() if k.lower() in REQUEST_HEADERS}
        destination = self.headers.get("Destination")
        if destination:
            parsed = urlsplit(destination)
            if (parsed.scheme or parsed.netloc) and (parsed.scheme not in {"http", "dav"} or
                    parsed.netloc != f"127.0.0.1:{self.server.server_port}"):
                raise BridgeError(502, "Destination must be on this mount")
            if parsed.query or parsed.fragment or not (parsed.path.startswith("/webdav/") or parsed.path.startswith(NC_PREFIX + "files/")):
                raise BridgeError(400, "Invalid Destination")
            result["Destination"] = f"https://{self.operation_upstream}{parsed.path}"
        return result

    def _upstream(self, method, path, headers, body=b""):
        conn = http.client.HTTPSConnection(self.operation_upstream, timeout=120)
        try:
            conn.request(method, path, body=body, headers=headers)
            reply = conn.getresponse()
            if reply.status in {502, 503, 504, 530}:
                self.server.invalidate_upstream(self.operation_upstream)
            if 300 <= reply.status < 400 and reply.status != 304:
                raise BridgeError(502, "Unexpected tunnel redirect")
            return conn, reply
        except BaseException:
            self.server.invalidate_upstream(self.operation_upstream)
            conn.close()
            raise

    def _reply(self, reply):
        self.response_started = True
        self.send_response(reply.status)
        for k, v in reply.getheaders():
            if k.lower() not in HOP_HEADERS:
                self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if self.command != "HEAD":
            while data := reply.read(128 * 1024):
                self.wfile.write(data)

    def _empty(self, status):
        self.response_started = True
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _chunk_action(self, path, action, headers, session=None, body=b"", **fields):
        outgoing = dict(headers)
        outgoing["X-StoreLimitless-DAV-Action"] = action
        if session:
            outgoing["X-StoreLimitless-DAV-Session"] = session
        for name, value in fields.items():
            if value is not None:
                outgoing["X-StoreLimitless-DAV-" + name] = str(value)
        conn, reply = self._upstream("POST", path, outgoing, body)
        try:
            if reply.status >= 400:
                return reply.status, reply.getheader("WWW-Authenticate"), None
            if reply.status == 204:
                return reply.status, None, {}
            data = reply.read(65537)
            if len(data) > 65536:
                raise BridgeError(502, "Invalid upload response")
            return reply.status, None, json.loads(data)
        finally:
            conn.close()

    def _send_chunk(self, endpoint, auth, session, data, offset):
        end = offset + len(data)
        for attempt in range(3):
            try:
                status, _, result = self._chunk_action(endpoint, "chunk", auth, session, data, Offset=offset)
                if status == 200 and isinstance(result, dict) and result.get("offset") == end:
                    return end
                if status not in {409, 429, 500, 502, 503, 504, 520, 522, 524}:
                    raise BridgeError(status if status >= 400 else 502, "DAV chunk rejected")
            except (OSError, http.client.HTTPException, ValueError):
                # A failed HTTP response may have arrived after the write.
                pass
            # Reconcile the server offset before retrying. Never append the
            # same bytes twice after a lost acknowledgement.
            try:
                status, _, result = self._chunk_action(endpoint, "status", auth, session)
                if status == 200 and isinstance(result, dict):
                    if result.get("status") != "receiving":
                        raise BridgeError(409, "DAV upload no longer receiving")
                    current = result.get("offset")
                    if current == end:
                        return end
                    if current != offset:
                        raise BridgeError(409, "Unexpected DAV upload offset")
                elif status not in {429, 500, 502, 503, 504, 520, 522, 524}:
                    raise BridgeError(status if status >= 400 else 502, "DAV upload status unavailable")
            except (OSError, http.client.HTTPException, ValueError):
                pass
            if attempt < 2:
                time.sleep(attempt + 1)
        raise BridgeError(502, "DAV chunk upload failed after retries")

    def _put(self, path, headers, length):
        if not self.server.slots.acquire(blocking=False):
            raise BridgeError(503, "Too many concurrent bridge uploads")
        session = None
        finished = False
        endpoint = "/webdav-chunks/" + path[len("/webdav/"):]
        # Preconditions apply to the destination at session creation only.
        control = {k: v for k, v in headers.items() if k.lower() in
                   {"authorization", "if-match", "if-none-match", "if", "lock-token", "content-range"}}
        auth = {k: v for k, v in control.items() if k.lower() == "authorization"}
        try:
            status, challenge, result = self._chunk_action(endpoint, "start", control, Total=length)
            if status == 401:
                self.response_started = True
                self.send_response(401)
                self.send_header("WWW-Authenticate", challenge or 'Basic realm="StoreLimitless WebDAV"')
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                return
            if status != 200 or not isinstance(result, dict):
                raise BridgeError(status if status >= 400 else 502, "Could not start DAV upload")
            session = result.get("session")
            if not isinstance(session, str) or not re.fullmatch(r"[0-9a-f]{32}", session):
                raise BridgeError(502, "Invalid upload session")
            offset = 0
            for data in self._body(length):
                offset = self._send_chunk(endpoint, auth, session, data, offset)
            status, _, _ = self._chunk_action(endpoint, "finish", auth, session, Total=offset)
            if status != 202:
                raise BridgeError(status if status >= 400 else 502, "Could not finalize DAV upload")
            finished = True
            while True:
                status, _, result = self._chunk_action(endpoint, "status", auth, session)
                if status != 200 or not isinstance(result, dict):
                    raise BridgeError(status if status >= 400 else 502, "DAV upload status unavailable")
                state = result.get("status")
                if state == "completed":
                    self._empty(result.get("http_status", 201))
                    return
                if state != "publishing":
                    raise BridgeError(502, "DAV storage publication failed")
                time.sleep(2)
        finally:
            if session:
                try:
                    self._chunk_action(endpoint, "release" if finished else "abort", auth, session)
                except Exception:
                    pass
            self.server.slots.release()

    def _handle(self):
        self.response_started = False
        self.close_connection = True
        try:
            path = self._validate()
            self.operation_upstream = self.server.select_operation_upstream(self.command, path)
            headers = self._headers()
            length = self._length()
            if self.command == "PUT" and path.startswith("/webdav/"):
                self._put(path, headers, length)
                return
            limit = NC_REQUEST_LIMIT if self.command == "PUT" and path.startswith(NC_PREFIX) else 65536
            if length is not None and length > limit:
                raise BridgeError(413, "DAV request too large")
            body = bytearray()
            for block in self._body(length):
                if len(body) + len(block) > limit:
                    raise BridgeError(413, "DAV request too large")
                body.extend(block)
            conn, reply = self._upstream(self.command, path, headers, bytes(body))
            try:
                self.server.record_nc_result(self.command, path, self.operation_upstream, reply.status)
                self._reply(reply)
            finally:
                conn.close()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except BridgeError as error:
            if not self.response_started:
                self.send_error(error.status, str(error))
        except (OSError, ValueError, http.client.HTTPException):
            if not self.response_started:
                self.send_error(502, "Direct tunnel connection failed")


for _method in DAV_METHODS:
    setattr(Handler, "do_" + _method, Handler._handle)


def mount_bridge(upstream, port=8765, resolver=None):
    with DAVBridge("127.0.0.1", port, upstream, resolver=resolver) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            print(f"WebDAV bridge: {server.address}", flush=True)
            print("Keep this terminal open while the mount is in use.", flush=True)
            result = subprocess.run(["gio", "mount", server.address], check=False)
            if result.returncode:
                return result.returncode
            while thread.is_alive():
                thread.join(1)
        except KeyboardInterrupt:
            return 0
        finally:
            server.shutdown()
    return 0


def mount_rclone(upstream, remote, username, mountpoint, port=8765, resolver=None):
    """Run an existing Nextcloud-configured rclone remote over the local relay."""
    if not re.fullmatch(r"[A-Za-z0-9 _.-]+:?", remote):
        raise ValueError("Provide a configured rclone remote name")
    remote = remote.rstrip(":") + ":"
    if not username or any(c in username for c in "/\\") or any(ord(c) < 32 for c in username):
        raise ValueError("Invalid StoreLimitless username")
    mountpoint = Path(mountpoint).expanduser().absolute()
    mountpoint.mkdir(parents=True, exist_ok=True)
    # Force the remote URL onto the loopback relay, regardless of stored config.
    # Only the relay resolves the public tunnel. VFS writes cache
    # permits normal file-manager copy/write operations, including unknown sizes.
    with DAVBridge("127.0.0.1", port, upstream, resolver=resolver) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        child = None
        try:
            print(f"StoreLimitless rclone mount: {mountpoint}", flush=True)
            local_url = f"http://127.0.0.1:{server.server_port}/remote.php/dav/files/{quote(username, safe='')}/"
            child = subprocess.Popen([
                "rclone", "mount", remote, str(mountpoint),
                "--webdav-url", local_url,
                "--webdav-user", username,
                "--webdav-vendor", "nextcloud",
                "--webdav-auth-redirect=false",
                "--webdav-nextcloud-chunk-size", "8Mi",
                "--vfs-cache-mode", "writes",
                "--dir-cache-time", "30s",
                "--low-level-retries", "20",
                "--no-update-modtime",
            ])
            return child.wait()
        except KeyboardInterrupt:
            return 0
        finally:
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            server.shutdown()
