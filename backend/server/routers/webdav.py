"""Authenticated WebDAV access to the StoreLimitless virtual filesystem.

No public share tokens or host filesystem paths are exposed. The HTTP adapter
uses existing metadata and transfer services, not a separate storage backend.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from collections import OrderedDict
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from time import monotonic
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

import aiofiles
from fastapi import APIRouter, HTTPException, Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.requests import ClientDisconnect

from backend.database.models import Directory, File, User
from backend.database.models.file import SYSTEM_CLIPBOARD_FILE_NAME
from backend.database.redis_server import Redis
from backend.ftp.filesystem.utils import FilesystemUtils
from backend.server.routers.directories import _rewrite_directory_tree_path
from backend.server.security import verify_password
from core.config import CLOUD_WEBDAV_ORIGIN, TRANSFER_PATH
from core.stream import Stream
from core.utils import get_file_mime_type

router = APIRouter()
METHODS = ["OPTIONS", "PROPFIND", "GET", "HEAD", "PUT", "MKCOL", "DELETE", "MOVE", "COPY", "PROPPATCH"]
DAV = "{DAV:}"
ET.register_namespace("D", "DAV:")
OC = "{http://owncloud.org/ns}"
ET.register_namespace("oc", "http://owncloud.org/ns")
NC_HASHES: OrderedDict[tuple, str] = OrderedDict()


def nc_hash_key(item):
    return (item.username, item.id, item.modified_at, item.size)


def nc_remember_hash(item, digest):
    key = nc_hash_key(item)
    NC_HASHES[key] = digest
    NC_HASHES.move_to_end(key)
    while len(NC_HASHES) > 4096:
        NC_HASHES.popitem(last=False)


def nc_checksum_valid(value, digest):
    if value is None:
        return True
    match = re.fullmatch(r"SHA1:([0-9a-fA-F]{40})", value, re.IGNORECASE)
    return bool(match and match.group(1).lower() == digest)
BASE_HEADERS = {
    "DAV": "1", "Allow": ", ".join(METHODS),
    "Cache-Control": "private, no-store", "CDN-Cache-Control": "no-store",
    "Vercel-CDN-Cache-Control": "no-store",
}
MAX_XML = 64 * 1024
# Stay below the usual 100 MB HTTP tunnel request ceiling.
CLOUD_PUT_LIMIT = 95 * 1024 * 1024
LOCAL_PUT_LIMIT = None  # Direct LAN uploads are limited by available staging storage.
AUTH_TTL = 60
AUTH_CACHE: OrderedDict[str, tuple[str, float]] = OrderedDict()
AUTH_GATE = asyncio.Semaphore(4)
# Bound repeated expensive password checks, including unknown usernames.
AUTH_ATTEMPTS: OrderedDict[str, tuple[int, float]] = OrderedDict()
WRITE_GATE = asyncio.Semaphore(4)


def response(status: int = 200, *, headers=None, content=None, media_type=None):
    return Response(content=content, status_code=status,
                    headers={**BASE_HEADERS, **(headers or {})}, media_type=media_type)


def challenge():
    raise HTTPException(401, "Authentication required", headers={
        **BASE_HEADERS, "WWW-Authenticate": 'Basic realm="StoreLimitless WebDAV", charset="UTF-8"'
    })


def cloud_mode():
    return os.environ.get("STORELIMITLESS_API_URL", "").startswith("https://")


def origin(request):
    configured = os.environ.get("STORELIMITLESS_API_URL", "")
    return configured.rstrip("/") if cloud_mode() else str(request.base_url).rstrip("/")


def allowed_origins(request) -> set[str]:
    # A stable CDN rewrite preserves the client's original Destination host,
    # while the request itself reaches the currently registered HTTPS tunnel.
    origins = {origin(request)}
    if cloud_mode():
        origins.add(CLOUD_WEBDAV_ORIGIN)
    return origins


async def authenticate(request: Request):
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic ") or len(header) > 2048:
        challenge()
    try:
        raw = base64.b64decode(header[6:], validate=True).decode("utf-8")
        username, password = raw.split(":", 1)
    except (ValueError, UnicodeError, binascii.Error):
        challenge()
    if not username or not password or len(username) > 255 or len(password.encode()) > 72:
        challenge()
    key = hashlib.sha256(raw.encode()).hexdigest()
    now = monotonic()
    cached = AUTH_CACHE.get(key)
    if cached is not None and cached[1] > now:
        user = await User.get(cached[0])
        if user is not None:
            AUTH_CACHE.move_to_end(key)
            return user
    # Do not trust arbitrary X-Forwarded-For from an untrusted client.
    peer = request.client.host if request.client else "unknown"
    count, until = AUTH_ATTEMPTS.get(peer, (0, 0))
    if until <= now:
        count, until = 0, now + 30
    if count >= 30:
        raise HTTPException(429, "Too many authentication attempts", headers={"Retry-After": "30"})
    AUTH_ATTEMPTS[peer] = (count + 1, until)
    AUTH_ATTEMPTS.move_to_end(peer)
    while len(AUTH_ATTEMPTS) > 1024:
        AUTH_ATTEMPTS.popitem(last=False)
    async with AUTH_GATE:
        # Authenticate against the durable account on a new credential session.
        user = await User.get_from_database(username)
        if user is None or not await asyncio.to_thread(verify_password, password, user.password):
            challenge()
        if await User.get(user.username) is None or cached is None:
            await Redis.set(f"user:{user.username}", user)
    AUTH_CACHE[key] = (user.username, monotonic() + AUTH_TTL)
    AUTH_CACHE.move_to_end(key)
    while len(AUTH_CACHE) > 512:
        AUTH_CACHE.popitem(last=False)
    return user


def normalize(path: str) -> Path:
    """Map URL path segments to the virtual account root, never host paths."""
    names = path.strip("/").split("/") if path.strip("/") else []
    for name in names:
        if (not name or len(name) > 255 or name in {".", "..", SYSTEM_CLIPBOARD_FILE_NAME}
                or any(ord(c) < 32 or c in "\\\x7f" for c in name)):
            raise HTTPException(400, "Invalid or reserved WebDAV path")
    target = Path("/home", *names)
    if not target.is_relative_to(Path("/home")) or len(target.relative_to(Path("/home")).parts) != len(names):
        raise HTTPException(400, "Invalid WebDAV path")
    return target


def href(path: Path, collection: bool = False, prefix: str = "/webdav/"):
    relative = path.relative_to(Path("/home")).as_posix()
    value = prefix + ("" if relative == "." else quote(relative, safe="/"))
    return value if not collection or value.endswith("/") else value + "/"


def destination(request: Request, username=None):
    value = request.headers.get("destination")
    if not value:
        raise HTTPException(400, "Missing Destination")
    try:
        parsed = urlsplit(value)
        if parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise HTTPException(400, "Invalid Destination")
        expected = { (urlsplit(value).scheme, urlsplit(value).netloc.lower())
                     for value in allowed_origins(request) }
        if (parsed.scheme or parsed.netloc) and (parsed.scheme, parsed.netloc.lower()) not in expected:
            raise HTTPException(502, "Destination must be on this WebDAV server")
        decoded = unquote(parsed.path, errors="strict")
        prefix = "/webdav/" if username is None else f"/remote.php/dav/files/{username}/"
        if not decoded.startswith(prefix):
            raise HTTPException(403, "Destination outside WebDAV account")
        return normalize(decoded[len(prefix):])
    except (ValueError, UnicodeError) as error:
        raise HTTPException(400, "Invalid Destination") from error


async def lookup(user, path: Path):
    """Resolve only active paths, including every ancestor; hide trashed trees."""
    directories = {d.path: d for d in await Directory.get_all(user.username)}
    root = Path("/home")
    if root not in directories:
        return None
    current = root
    names = path.relative_to(root).parts
    for name in names[:-1]:
        current /= name
        if current not in directories:
            return None
    if path in directories:
        return directories[path]
    if not names:
        return None
    parent = directories.get(path.parent)
    if parent is None:
        return None
    return await File.get(user.username, did=parent.id, name=path.name, load_links=False)


def etag(item):
    identity = f"{type(item).__name__}:{item.id}:{item.modified_at.isoformat()}"
    return '"' + hashlib.sha256(identity.encode()).hexdigest() + '"'


def check_preconditions(request, item):
    match = request.headers.get("if-match")
    none = request.headers.get("if-none-match")
    current = etag(item) if item is not None else None
    if match and (item is None or (match.strip() != "*" and current not in [x.strip() for x in match.split(",")])):
        raise HTTPException(412, "Resource changed")
    if none and item is not None and (none.strip() == "*" or current in [x.strip() for x in none.split(",")]):
        if request.method in {"GET", "HEAD"}:
            return response(304, headers={"ETag": current})
        raise HTTPException(412, "Resource already exists")
    return None


async def limited_body(request, limit):
    result = bytearray()
    async for chunk in request.stream():
        if len(result) + len(chunk) > limit:
            raise HTTPException(413, "Request body too large")
        result.extend(chunk)
    return bytes(result)


def requested_properties(body):
    if not body.strip():
        return None, False
    # Avoid DTD/entity expansion, including alternate encodings.
    try:
        text = body.decode("utf-8")
        if "<!" in text:
            raise ValueError("DTD not supported")
        tree = ET.fromstring(text)
        if tree.tag != DAV + "propfind":
            raise ValueError("Invalid propfind")
        prop = tree.find(DAV + "prop")
        if prop is not None:
            return [child.tag for child in prop], False
        if tree.find(DAV + "propname") is not None:
            return None, True
        if tree.find(DAV + "allprop") is not None:
            return None, False
        raise ValueError("Invalid propfind")
    except (ET.ParseError, ValueError, UnicodeError) as error:
        raise HTTPException(400, "Invalid WebDAV XML") from error


def append_properties(root, path, item, names, names_only, prefix="/webdav/"):
    is_dir = isinstance(item, Directory)
    entry = ET.SubElement(root, DAV + "response")
    ET.SubElement(entry, DAV + "href").text = href(path, is_dir, prefix)
    props = {
        DAV + "displayname": path.name if path != Path("/home") else "StoreLimitless",
        DAV + "resourcetype": None,
        DAV + "getlastmodified": format_datetime(item.modified_at.astimezone(timezone.utc), usegmt=True),
        DAV + "getetag": etag(item),
        DAV + "supportedlock": None,
        DAV + "lockdiscovery": None,
    }
    if not is_dir:
        props[DAV + "getcontentlength"] = str(item.size)
        props[DAV + "getcontenttype"] = item.type or "application/octet-stream"
        if prefix.startswith("/remote.php/dav/") and nc_hash_key(item) in NC_HASHES:
            props[OC + "checksums"] = NC_HASHES[nc_hash_key(item)]
    selected = list(props) if names is None else names
    for available, status in [(True, "HTTP/1.1 200 OK"), (False, "HTTP/1.1 404 Not Found")]:
        group = [tag for tag in selected if (tag in props) == available]
        if not group:
            continue
        stat = ET.SubElement(entry, DAV + "propstat")
        container = ET.SubElement(stat, DAV + "prop")
        for tag in group:
            element = ET.SubElement(container, tag)
            if available and not names_only:
                if tag == OC + "checksums":
                    ET.SubElement(element, OC + "checksum").text = "SHA1:" + props[tag]
                else:
                    element.text = props[tag]
                if tag == DAV + "resourcetype" and is_dir:
                    ET.SubElement(element, DAV + "collection")
        ET.SubElement(stat, DAV + "status").text = status


async def propfind(request, user, path, item, prefix=None):
    depth = request.headers.get("depth", "infinity")
    if depth not in {"0", "1"}:
        return response(403, content=b'<D:error xmlns:D="DAV:"><D:propfind-finite-depth/></D:error>',
                        media_type="application/xml")
    names, names_only = requested_properties(await limited_body(request, MAX_XML))
    root = ET.Element(DAV + "multistatus")
    # The dedicated Worker mounts the collection at its root. This changes
    # response hrefs only; authentication and path validation are unchanged.
    if prefix is None:
        prefix = "/" if cloud_mode() and request.headers.get("X-StoreLimitless-DAV-Root") == "1" else "/webdav/"
    append_properties(root, path, item, names, names_only, prefix)
    if depth == "1" and isinstance(item, Directory):
        for child in await Directory.get_all(user.username, directory=item.path):
            append_properties(root, child.path, child, names, names_only, prefix)
        for child in await File.get_all(user.username, directory_id=item.id):
            append_properties(root, item.path / child.name, child, names, names_only, prefix)
    return response(207, content=ET.tostring(root, encoding="utf-8", xml_declaration=True),
                    media_type="application/xml")


def byte_range(value, size):
    if value is None:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", value.strip())
    if not match or size <= 0:
        raise ValueError("Invalid range")
    first, last = match.groups()
    if not first:
        if not last or int(last) <= 0:
            raise ValueError("Invalid suffix")
        return max(0, size - int(last)), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        raise ValueError("Invalid range")
    return start, end


async def read_file(request, item):
    if isinstance(item, Directory):
        return response(200, content="Use a WebDAV client to browse this collection.", media_type="text/plain")
    headers = {
        "Accept-Ranges": "bytes",
        "ETag": etag(item),
        "Last-Modified": format_datetime(item.modified_at.astimezone(timezone.utc), usegmt=True),
        "X-Content-Type-Options": "nosniff",
        # Never serve uploaded HTML/scripts as active content on the API origin.
        "Content-Security-Policy": "sandbox; default-src 'none'",
    }
    mime = item.type or "application/octet-stream"
    if mime.lower().split(";")[0] in {"text/html", "application/xhtml+xml", "image/svg+xml", "text/javascript", "application/javascript", "text/xml", "application/xml"}:
        mime = "application/octet-stream"
    value = request.headers.get("range")
    if request.headers.get("if-range") not in (None, headers["ETag"], headers["Last-Modified"]):
        value = None
    try:
        start, end = byte_range(value, item.size)
    except ValueError:
        return response(416, headers={**headers, "Content-Range": f"bytes */{item.size}"})
    status = 206 if value is not None else 200
    headers["Content-Length"] = str(end - start + 1)
    if value is not None:
        headers["Content-Range"] = f"bytes {start}-{end}/{item.size}"
    if request.method == "HEAD" or item.size == 0:
        return response(status, headers=headers, media_type=mime)
    await item.ensure_links()
    stream = await Stream.prepare(item, f"bytes={start}-{end}", progressive=True)
    return StreamingResponse(stream.stream(), status_code=status,
                             headers={**BASE_HEADERS, **headers}, media_type=mime)


async def put(request, user, path, item, nextcloud=False):
    if isinstance(item, Directory) or request.headers.get("content-range"):
        raise HTTPException(409, "Cannot write a collection or a partial PUT")
    parent = await lookup(user, path.parent)
    if not isinstance(parent, Directory):
        raise HTTPException(409, "Parent collection does not exist")
    limit = CLOUD_PUT_LIMIT if cloud_mode() else LOCAL_PUT_LIMIT
    length = request.headers.get("content-length")
    try:
        expected = int(length) if length is not None else None
        if expected is not None and expected < 0:
            raise ValueError()
    except ValueError:
        raise HTTPException(400, "Invalid Content-Length")
    if limit is not None and expected is not None and expected > limit:
        raise HTTPException(413, "WebDAV upload exceeds request limit")
    async with WRITE_GATE:
        staging = TRANSFER_PATH / "webdav"
        staging.mkdir(parents=True, exist_ok=True)
        if expected is not None and expected > shutil.disk_usage(staging).free:
            raise HTTPException(507, "Insufficient staging storage")
        with tempfile.TemporaryDirectory(prefix="put-", dir=staging) as folder:
            payload = Path(folder) / "payload"
            size = 0
            sha1 = hashlib.sha1(usedforsecurity=False) if nextcloud else None
            async with aiofiles.open(payload, "wb") as output:
                async for block in request.stream():
                    size += len(block)
                    if limit is not None and size > limit:
                        raise HTTPException(413, "WebDAV upload exceeds request limit")
                    await output.write(block)
                    if sha1 is not None:
                        sha1.update(block)
            if expected is not None and size != expected:
                raise HTTPException(400, "Incomplete upload")
            if sha1 is not None and not nc_checksum_valid(request.headers.get("OC-Checksum"), sha1.hexdigest()):
                raise HTTPException(400, "Upload checksum mismatch")
            staged = File(directory_id=parent.id, name=path.name, type=get_file_mime_type(path.name),
                          size=size, links=[], username=user.username, modified_at=datetime.now(timezone.utc))
            # Same acknowledged upload and compare-and-swap replacement as FTP.
            await FilesystemUtils.upload_file(staged, payload, replacement=item)
            if sha1 is not None:
                nc_remember_hash(item if item is not None else staged, sha1.hexdigest())
    return response(204 if item is not None else 201)


async def move_or_copy(request, user, path, item, username=None):
    dest = destination(request, username)
    if dest == Path("/home") or dest == path or path in dest.parents:
        raise HTTPException(403, "Invalid destination")
    parent = await lookup(user, dest.parent)
    if not isinstance(parent, Directory):
        raise HTTPException(409, "Destination parent does not exist")
    existing = await lookup(user, dest)
    overwrite = request.headers.get("overwrite", "T").upper()
    if overwrite not in {"T", "F"}:
        raise HTTPException(400, "Invalid Overwrite header")
    if existing is not None and overwrite == "F":
        raise HTTPException(412, "Destination exists")
    if isinstance(item, Directory):
        if existing is not None or request.method == "COPY":
            raise HTTPException(409, "Collection overwrite or copy is not supported")
        await _rewrite_directory_tree_path(user, item, dest)
        return response(201)
    if isinstance(existing, Directory):
        raise HTTPException(409, "Destination is a collection")
    if request.method == "MOVE" and existing is None:
        item.name = dest.name
        item.directory_id = parent.id
        await item.update(include_links=False)
        return response(201)
    # References are immutable attachment identities. Copying needs no payload
    # download or upload. Existing destination identity is preserved on overwrite.
    await item.ensure_links()
    staged = File(directory_id=parent.id, name=dest.name, type=item.type, size=item.size,
                  links=list(item.links), username=user.username, modified_at=datetime.now(timezone.utc))
    if existing is None:
        await staged.save()
        if staged.name != dest.name:
            await staged.move_to_trash()
            raise HTTPException(409, "Destination changed concurrently")
    else:
        await existing.replace_uploaded_content(staged)
    if request.method == "MOVE":
        # Publish destination before trashing source, so a failed move cannot
        # lose the only copy. A failure here can leave both copies visible.
        await item.move_to_trash()
    return response(204 if existing is not None else 201)


@router.api_route("/webdav", methods=METHODS, include_in_schema=False)
@router.api_route("/webdav/{path:path}", methods=METHODS, include_in_schema=False)
async def webdav(request: Request, path: str = ""):
    return await _webdav(request, path)


@router.api_route("/remote.php/dav/files/{username}", methods=METHODS + ["PATCH"], include_in_schema=False)
@router.api_route("/remote.php/dav/files/{username}/{path:path}", methods=METHODS + ["PATCH"], include_in_schema=False)
async def nextcloud_files(request: Request, username: str, path: str = ""):
    return await _webdav(request, path, username)


async def _webdav(request, path, username=None):
    # Require TLS for cloud credentials; Uvicorn trusts the loopback cloudflared
    # proxy's forwarded scheme. Local mode remains compatible with LAN clients.
    if cloud_mode() and request.url.scheme != "https":
        raise HTTPException(403, "Use the HTTPS WebDAV endpoint")
    if request.method == "OPTIONS":
        headers = {"MS-Author-Via": "DAV"}
        if cloud_mode():
            # The tunnel origin is already public in API discovery. This lets
            # startup distinguish a stale registry/other backend from this one.
            headers["X-StoreLimitless-WebDAV-Upstream"] = os.environ["STORELIMITLESS_API_URL"].rstrip("/")
        return response(200, headers=headers)
    # Basic credentials may be sent automatically by browsers; prevent
    # cross-origin mutations and cross-site form submissions.
    if request.method not in {"GET", "HEAD", "PROPFIND"}:
        request_origin = request.headers.get("origin")
        if ((request_origin is not None and request_origin not in allowed_origins(request))
                or request.headers.get("sec-fetch-site") == "cross-site"):
            raise HTTPException(403, "Cross-origin WebDAV writes are not permitted")
        if request.headers.get("if") or request.headers.get("lock-token"):
            raise HTTPException(412, "WebDAV lock tokens are not supported")
    user = await authenticate(request)
    if username is not None and user.username != username:
        raise HTTPException(403, "WebDAV account mismatch")
    target = normalize(path)
    item = await lookup(user, target)
    condition = check_preconditions(request, item)
    if condition is not None:
        return condition
    try:
        if request.method == "PUT":
            return await put(request, user, target, item, nextcloud=username is not None)
        if request.method == "MKCOL":
            if item is not None:
                return response(405)
            if await limited_body(request, MAX_XML):
                return response(415)
            if not isinstance(await lookup(user, target.parent), Directory):
                return response(409)
            directory = Directory(path=target, username=user.username, modified_at=datetime.now(timezone.utc))
            await directory.save()
            if directory.path != target:
                await directory.move_to_trash()
                return response(409)
            return response(201)
        if item is None:
            return response(404)
        if request.method == "PROPFIND":
            prefix = f"/remote.php/dav/files/{quote(username, safe='')}/" if username is not None else None
            return await propfind(request, user, target, item, prefix)
        if request.method in {"GET", "HEAD"}:
            return await read_file(request, item)
        if request.method == "PATCH" and username is not None:
            if not isinstance(item, File) or request.headers.get("X-Recalculate-Hash", "").lower() != "sha1":
                return response(400)
            digest = NC_HASHES.get(nc_hash_key(item))
            if digest is None:
                return response(501)
            return response(204, headers={"OC-Checksum": "SHA1:" + digest})
        if request.method == "PROPPATCH":
            # No dead properties are persisted. Reject rather than fake success.
            return response(403)
        if target == Path("/home"):
            return response(403)
        if request.method == "DELETE":
            await item.move_to_trash()
            return response(204)
        if request.method in {"MOVE", "COPY"}:
            return await move_or_copy(request, user, target, item, username)
    except ClientDisconnect:
        return response(400)
    except OSError:
        # Storage failures never masquerade as successful writes or EOF.
        return response(502)
    return response(405)

# A loopback DAV adapter sends ordinary PUT bodies as sequential, bounded
# HTTPS requests. The original standard DAV endpoint remains compatible.
# Sessions are deliberately process-local, like temporary staging itself.
CHUNK_SIZE = 8 * 1024 * 1024
CHUNK_IDLE_SECONDS = 900
CHUNK_RESULT_SECONDS = 600
CHUNK_MAX_SESSIONS = 8
CHUNK_SESSIONS: dict[str, dict] = {}


def _chunk_cleanup(session_id, session):
    if CHUNK_SESSIONS.get(session_id) is not session:
        return
    CHUNK_SESSIONS.pop(session_id, None)
    session["directory"].cleanup()


async def _expire_chunk_session(session_id, session):
    while CHUNK_SESSIONS.get(session_id) is session:
        await asyncio.sleep(30)
        async with session["lock"]:
            if session["status"] == "publishing":
                continue
            timeout = CHUNK_IDLE_SECONDS if session["status"] == "receiving" else CHUNK_RESULT_SECONDS
            if monotonic() - session["updated"] >= timeout:
                _chunk_cleanup(session_id, session)
                return


async def _publish_chunk_session(session):
    try:
        async with WRITE_GATE:
            await FilesystemUtils.upload_file(session["file"], session["payload"], replacement=session["replacement"])
        session["status"] = "completed"
    except asyncio.CancelledError:
        session["status"] = "error"
        raise
    except Exception:
        session["status"] = "error"
    finally:
        session["updated"] = monotonic()
        session["directory"].cleanup()


@router.post("/webdav-chunks/{path:path}", include_in_schema=False)
async def webdav_chunks(request: Request, path: str):
    """Private extension used by the local adapter, never a partial DAV PUT."""
    if cloud_mode() and request.url.scheme != "https":
        raise HTTPException(403, "Use HTTPS")
    request_origin = request.headers.get("origin")
    if ((request_origin is not None and request_origin not in allowed_origins(request))
            or request.headers.get("sec-fetch-site") == "cross-site"):
        raise HTTPException(403, "Cross-origin writes are not permitted")
    if request.headers.get("if") or request.headers.get("lock-token"):
        raise HTTPException(412, "WebDAV lock tokens are not supported")
    user = await authenticate(request)
    target = normalize(path)
    action = request.headers.get("X-StoreLimitless-DAV-Action", "")
    session_id = request.headers.get("X-StoreLimitless-DAV-Session", "")
    if action == "start":
        if dav_active_uploads() >= CHUNK_MAX_SESSIONS:
            raise HTTPException(503, "Too many staged DAV uploads")
        if target == Path("/home") or request.headers.get("content-range"):
            raise HTTPException(409, "Cannot write a collection or a partial PUT")
        item = await lookup(user, target)
        check_preconditions(request, item)
        parent = await lookup(user, target.parent)
        if isinstance(item, Directory) or not isinstance(parent, Directory):
            raise HTTPException(409, "Invalid upload destination")
        raw_total = request.headers.get("X-StoreLimitless-DAV-Total")
        try:
            total = int(raw_total) if raw_total is not None else None
            if total is not None and total < 0:
                raise ValueError()
        except ValueError:
            raise HTTPException(400, "Invalid upload size")
        if dav_active_uploads() >= CHUNK_MAX_SESSIONS:
            raise HTTPException(503, "Too many staged DAV uploads")
        staging = TRANSFER_PATH / "webdav"
        directory = None
        try:
            staging.mkdir(parents=True, exist_ok=True)
            if total is not None and total > shutil.disk_usage(staging).free:
                raise HTTPException(507, "Insufficient staging storage")
            directory = tempfile.TemporaryDirectory(prefix="chunks-", dir=staging)
            payload = Path(directory.name) / "payload"
            payload.touch()
        except OSError:
            if directory is not None:
                directory.cleanup()
            raise HTTPException(507, "Insufficient staging storage")
        session_id = uuid4().hex
        session = {"owner": user.username, "target": target, "directory": directory,
                   "payload": payload, "replacement": item, "total": total, "size": 0,
                   "file": File(directory_id=parent.id, name=target.name, type=get_file_mime_type(target.name),
                                size=0, links=[], username=user.username, modified_at=datetime.now(timezone.utc)),
                   "lock": asyncio.Lock(), "status": "receiving", "updated": monotonic()}
        CHUNK_SESSIONS[session_id] = session
        session["expiry_task"] = asyncio.create_task(_expire_chunk_session(session_id, session))
        return JSONResponse({"session": session_id, "offset": 0})
    session = CHUNK_SESSIONS.get(session_id)
    if not session or session["owner"] != user.username or session["target"] != target:
        raise HTTPException(404, "DAV upload not found")
    async with session["lock"]:
        if CHUNK_SESSIONS.get(session_id) is not session:
            raise HTTPException(404, "DAV upload expired")
        session["updated"] = monotonic()
        if action == "status":
            return JSONResponse({"status": session["status"], "offset": session["size"],
                                 "http_status": 204 if session["replacement"] is not None else 201})
        if action == "release":
            if session["status"] not in {"completed", "error"}:
                raise HTTPException(409, "Upload is still active")
            _chunk_cleanup(session_id, session)
            return response(204)
        if action == "abort":
            if session["status"] == "receiving":
                _chunk_cleanup(session_id, session)
                return response(204)
            raise HTTPException(409, "Upload is already finalizing or finished")
        if session["status"] != "receiving":
            raise HTTPException(409, "Upload is not receiving")
        if action == "chunk":
            try:
                offset = int(request.headers.get("X-StoreLimitless-DAV-Offset", "-1"))
                if offset != session["size"]:
                    raise ValueError()
            except ValueError:
                raise HTTPException(409, "Unexpected chunk offset")
            block = await limited_body(request, CHUNK_SIZE)
            if not block or (session["total"] is not None and offset + len(block) > session["total"]):
                raise HTTPException(400, "Invalid chunk size")
            try:
                async with aiofiles.open(session["payload"], "ab") as output:
                    await output.write(block)
            except OSError:
                _chunk_cleanup(session_id, session)
                raise HTTPException(507, "Insufficient staging storage")
            session["size"] += len(block)
            session["updated"] = monotonic()
            return JSONResponse({"offset": session["size"]})
        if action == "finish":
            try:
                final_size = int(request.headers.get("X-StoreLimitless-DAV-Total", "-1"))
            except ValueError:
                raise HTTPException(400, "Invalid upload size")
            if final_size != session["size"] or (session["total"] is not None and final_size != session["total"]):
                raise HTTPException(400, "Incomplete upload")
            session["file"].size = final_size
            session["status"] = "publishing"
            session["publish_task"] = asyncio.create_task(_publish_chunk_session(session))
            return JSONResponse({"status": "publishing"}, status_code=202)
        raise HTTPException(400, "Unknown DAV upload action")


# Rclone's Nextcloud WebDAV compatibility (range-named chunks). The temporary
# namespace is account-scoped and never appears in the user's file tree.
NC_SESSIONS: dict[tuple[str, str], dict] = {}
NC_CHUNK_LIMIT = 16 * 1024 * 1024
NC_MAX_PARTS = 100000
NC_MAX_RESULTS = 1024


def dav_active_uploads():
    return sum(session["status"] in {"receiving", "publishing"}
               for sessions in (CHUNK_SESSIONS, NC_SESSIONS) for session in sessions.values())


def nc_prune_results():
    results = sorted(((session["updated"], key, session) for key, session in NC_SESSIONS.items()
                      if session["status"] in {"completed", "error"}), key=lambda entry: entry[0])
    for _, key, session in results[:-NC_MAX_RESULTS]:
        nc_cleanup(key, session)


def nc_range(name):
    match = re.fullmatch(r"(\d{1,18})-(\d{1,18})", name)
    if not match:
        raise HTTPException(400, "Expected Rclone byte-range chunk name")
    start, end = map(int, match.groups())
    if end < start or end - start + 1 > NC_CHUNK_LIMIT:
        raise HTTPException(413, "Invalid or oversized chunk range")
    return start, end + 1


def nc_cleanup(key, session):
    if NC_SESSIONS.get(key) is session:
        NC_SESSIONS.pop(key, None)
        session["directory"].cleanup()


async def nc_expire(key, session):
    while NC_SESSIONS.get(key) is session:
        await asyncio.sleep(30)
        async with session["lock"]:
            if session["status"] != "publishing" and monotonic() - session["updated"] >= (
                CHUNK_IDLE_SECONDS if session["status"] == "receiving" else CHUNK_RESULT_SECONDS
            ):
                nc_cleanup(key, session)
                return


async def nc_publish(session):
    try:
        async with WRITE_GATE:
            await FilesystemUtils.upload_file(session["file"], session["payload"], replacement=session["replacement"])
        nc_remember_hash(session["replacement"] if session["replacement"] is not None else session["file"],
                         session["sha1"].hexdigest())
        session["status"] = "completed"
    except asyncio.CancelledError:
        session["status"] = "error"
        raise
    except Exception:
        session["status"] = "error"
    finally:
        session["updated"] = monotonic()
        session["parts"].clear()
        session["directory"].cleanup()
        nc_prune_results()


@router.api_route("/remote.php/dav/uploads/{username}/{upload_id}", methods=["MKCOL", "DELETE"], include_in_schema=False)
@router.api_route("/remote.php/dav/uploads/{username}/{upload_id}/{part:path}",
                  methods=["MKCOL", "PUT", "MOVE", "DELETE"], include_in_schema=False)
async def nextcloud_upload(request: Request, username: str, upload_id: str, part: str = ""):
    if cloud_mode() and request.url.scheme != "https":
        raise HTTPException(403, "Use HTTPS")
    if ((request.headers.get("origin") is not None and request.headers["origin"] not in allowed_origins(request))
            or request.headers.get("sec-fetch-site") == "cross-site"):
        raise HTTPException(403, "Cross-origin writes are not permitted")
    if request.headers.get("if") or request.headers.get("lock-token"):
        raise HTTPException(412, "WebDAV lock tokens are not supported")
    user = await authenticate(request)
    if user.username != username:
        raise HTTPException(403, "WebDAV account mismatch")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", upload_id):
        raise HTTPException(400, "Invalid upload directory")
    key = (username, upload_id)
    session = NC_SESSIONS.get(key)
    if request.method == "MKCOL" and not part:
        if await limited_body(request, MAX_XML):
            raise HTTPException(415, "Unexpected MKCOL body")
        if key in NC_SESSIONS:
            return response(405)
        if dav_active_uploads() >= CHUNK_MAX_SESSIONS:
            raise HTTPException(503, "Too many staged uploads")
        staging = TRANSFER_PATH / "webdav"
        directory = None
        try:
            staging.mkdir(parents=True, exist_ok=True)
            directory = tempfile.TemporaryDirectory(prefix="nc-", dir=staging)
            payload = Path(directory.name) / "payload"
            payload.touch()
        except OSError:
            if directory is not None:
                directory.cleanup()
            raise HTTPException(507, "Insufficient staging storage")
        session = {"directory": directory, "payload": payload, "size": 0, "parts": {},
                   "sha1": hashlib.sha1(usedforsecurity=False),
                   "status": "receiving", "updated": monotonic(), "lock": asyncio.Lock()}
        NC_SESSIONS[key] = session
        session["expiry_task"] = asyncio.create_task(nc_expire(key, session))
        nc_prune_results()
        return response(201)
    if session is None:
        # Rclone may interpret 404 after 423 on MOVE as success. A lost session
        # must instead be an explicit failure, never a successful upload.
        return response(409 if request.method == "MOVE" else 404)
    async with session["lock"]:
        if NC_SESSIONS.get(key) is not session:
            return response(409 if request.method == "MOVE" else 404)
        session["updated"] = monotonic()
        if request.method == "DELETE" and not part:
            if session["status"] == "publishing":
                return response(423)
            nc_cleanup(key, session)
            return response(204)
        if request.method == "PUT":
            if session["status"] != "receiving":
                return response(409)
            start, end = nc_range(part)
            block = await limited_body(request, NC_CHUNK_LIMIT)
            if len(block) != end - start:
                return response(400)
            digest = hashlib.sha256(block).digest()
            previous = session["parts"].get(start)
            if previous is not None:
                # A lost acknowledgement can be retried without appending bytes.
                return response(204 if previous == (end, digest) else 409)
            if start != session["size"] or len(session["parts"]) >= NC_MAX_PARTS:
                return response(409)
            try:
                async with aiofiles.open(session["payload"], "ab") as output:
                    await output.write(block)
            except OSError:
                nc_cleanup(key, session)
                return response(507)
            session["parts"][start] = (end, digest)
            session["sha1"].update(block)
            session["size"] = end
            return response(201)
        if request.method == "MOVE" and part == ".file":
            dest = destination(request, username)
            if dest == Path("/home"):
                return response(403)
            if session["status"] != "receiving":
                if dest != session.get("target"):
                    return response(409)
                if session["status"] == "completed":
                    return response(session["http_status"])
                return response(423 if session["status"] == "publishing" else 502)
            total = request.headers.get("OC-Total-Length")
            if total is not None:
                if not re.fullmatch(r"[0-9]{1,19}", total) or int(total) != session["size"]:
                    return response(400)
            if not session["parts"]:
                return response(400)
            if not nc_checksum_valid(request.headers.get("OC-Checksum"), session["sha1"].hexdigest()):
                return response(400)
            existing = await lookup(user, dest)
            check_preconditions(request, existing)
            parent = await lookup(user, dest.parent)
            if isinstance(existing, Directory) or not isinstance(parent, Directory):
                return response(409)
            overwrite = request.headers.get("overwrite", "T").upper()
            if overwrite not in {"T", "F"}:
                return response(400)
            if existing is not None and overwrite == "F":
                return response(412)
            staged = File(directory_id=parent.id, name=dest.name, type=get_file_mime_type(dest.name),
                          size=session["size"], links=[], username=user.username,
                          modified_at=datetime.now(timezone.utc))
            session.update(target=dest, file=staged, replacement=existing,
                           http_status=204 if existing is not None else 201, status="publishing")
            session["publish_task"] = asyncio.create_task(nc_publish(session))
            # Return promptly before Cloudflare's response timeout. Rclone
            # retries 423 with backoff until the real publication completes.
            return response(423, headers={"Retry-After": "5"})
        return response(405)
