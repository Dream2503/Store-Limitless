"""Real StoreLimitless service checks against a disposable test instance."""
import argparse
import base64
from contextlib import contextmanager
import ftplib
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import subprocess
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4
import wave
import zipfile

import requests

PROVIDERS = ("http", "http_directory", "drive", "drive_folder", "youtube", "torrent")
SERVICES = ("discord", *PROVIDERS, "ftp", "database")
LIMIT = 128 * 1024 * 1024
DEFAULT_REDIS_URL = "redis://localhost:6379"


class CheckFailed(Exception):
    pass


class HTTPStatusFailed(CheckFailed):
    """Carry the status without exposing response bodies or credentials."""

    def __init__(self, method, status):
        self.status = status
        super().__init__(f"{method} request returned HTTP {status}")


def require(condition, message):
    if not condition:
        raise CheckFailed(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_config():
    path = os.environ.get("STORELIMITLESS_TEST_CONFIG")
    require(path, "Set STORELIMITLESS_TEST_CONFIG to a private JSON file outside the repository")
    path = Path(path).expanduser().resolve()
    require(Path(__file__).resolve().parents[2] not in path.parents, "Keep integration configuration outside the repository")
    config = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(config, dict) and config.get("disposable") is True, "Explicit disposable test environment acknowledgement required")
    return config


def validate(config, services):
    parsed = urlsplit(config.get("api_url", ""))
    require(parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"} and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment and parsed.path in {"", "/"}, "API must be a dedicated loopback HTTP instance")
    for key in ("account", "other_account") if "database" in services else ("account",):
        account = config.get(key, {})
        require(isinstance(account, dict) and isinstance(account.get("username"), str)
                and re.fullmatch(r"sltest_[A-Za-z0-9_-]{1,25}", account["username"])
                and isinstance(account.get("password"), str) and account["password"],
                f"Configure {key} with a sltest_ username and test-only password")
    if "database" in services:
        require(config["account"]["username"] != config["other_account"]["username"], "Database ownership test needs two distinct accounts")
        import psycopg  # noqa: F401
        import redis  # noqa: F401
    require(type(config.get("timeout", 300)) is int and 10 <= config.get("timeout", 300) <= 1800, "Timeout must be 10-1800 seconds")
    for name in services:
        if name not in PROVIDERS:
            continue
        fixture = config.get("fixtures", {}).get(name, {})
        link = urlsplit(fixture.get("url", ""))
        host = (link.hostname or "").lower().removeprefix("www.")
        if name == "torrent":
            require(link.scheme == "magnet" and "xt=urn:" in link.query, "Torrent fixture must be a magnet URI")
        else:
            require(link.scheme in {"http", "https"} and host and not link.username and not link.password, "Invalid fixture URL")
            if name.startswith("drive"):
                require(host == "drive.google.com" and ("/folders/" in link.path) == (name == "drive_folder"), "Use the matching Drive file or folder URL")
            if name == "youtube":
                require(host in {"youtube.com", "youtu.be"} or host.endswith(".youtube.com"), "Use a YouTube fixture URL")
            if name == "http_directory":
                require(link.path.endswith("/"), "HTTP directory fixture requires trailing slash")
        expected = fixture.get("sha256", {})
        require(isinstance(expected, dict) and expected, "Every fixture requires expected relative file paths and SHA-256 values")
        for path, checksum in expected.items():
            require(path and not path.startswith("/") and "\\" not in path and all(p not in {"", ".", ".."} for p in path.split("/")) and re.fullmatch(r"[0-9a-f]{64}", checksum), "Invalid expected path or SHA-256")
        selected = fixture.get("selected_files")
        require(selected is None or (name in {"torrent", "http_directory"} and isinstance(selected, list) and selected and all(type(i) is int and i >= 0 for i in selected)), "Invalid fixture selection")
    if "ftp" in services:
        require(type(config.get("ftp_port", 2121)) is int and 1 <= config.get("ftp_port", 2121) <= 65535, "Invalid FTP port")


class API:
    def __init__(self, config):
        self.base = config["api_url"].rstrip("/")
        self.session = requests.Session()
        self.session.trust_env = False
        self.token = None

    def call(self, method, path, *, expected=200, binary=False, headers=None, with_status=False, **kwargs):
        headers = dict(headers or {})
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        # Never forward credentials across redirects or print URL/response details.
        with self.session.request(method, self.base + path, headers=headers, timeout=(5, 30), allow_redirects=False, stream=True, **kwargs) as response:
            if response.status_code not in ((expected,) if isinstance(expected, int) else expected):
                raise HTTPStatusFailed(method, response.status_code)
            if binary:
                data = bytearray()
                deadline = time.monotonic() + 300
                for chunk in response.iter_content(65536):
                    require(time.monotonic() < deadline, "Fixture download timed out")
                    data.extend(chunk)
                    require(len(data) <= LIMIT, "Download exceeded fixture limit")
                return bytes(data), response.headers
            result = response.json()
            return (response.status_code, result) if with_status else result

    def login(self, account):
        credentials = {"username": account["username"], "password": account["password"]}
        result = self.call("POST", "/auth/login", json=credentials)
        require(isinstance(result, list) and len(result) == 3 and isinstance(result[0], dict)
                and isinstance(result[1], dict) and result[1].get("username") == account["username"],
                "Login returned an unexpected account")
        token = result[0].get("access_token")
        require(isinstance(token, str) and token, "Login did not return an access token")
        self.token = token

    def ensure_account(self, account):
        """Authenticate first; register only after a definitive login rejection."""
        require(self.token is None, "Account provisioning requires a fresh API session")
        try:
            self.login(account)
            return False
        except HTTPStatusFailed as error:
            if error.status != 401:
                raise

        registration = {"username": account["username"], "password": account["password"],
                        "first_name": "Integration", "last_name": "Test"}
        # The real endpoint returns HTTP 400 for duplicate usernames. Accept
        # only that specific rejection, then require authentication (including
        # the concurrent-registration case). Never reset an existing password.
        status, result = self.call("POST", "/auth/register", json=registration, expected=(200, 400), with_status=True)
        created = status == 200 and isinstance(result, dict) and result.get("message") == "User registered successfully"
        duplicate = status == 400 and isinstance(result, dict) and result.get("detail") == "Username already registered"
        require(created or duplicate, "Test account registration was rejected")
        try:
            self.login(account)
        except HTTPStatusFailed as error:
            if error.status == 401:
                raise CheckFailed("Test account credentials rejected after registration; check the private config. Existing passwords are not changed.") from None
            raise
        return created

    def logout(self):
        if self.token:
            self.call("POST", "/auth/logout")
            self.token = None

    def tree(self, refresh=False):
        return self.call("GET", "/auth/tree", params={"refresh": str(refresh).lower()})

    def link(self, fid):
        return self.call("POST", f"/auth/file/{fid}/download-link")["public_token"]

    def download(self, fid):
        return self.call("GET", "/public/download/" + self.link(fid), binary=True)[0]


class Workspace:
    def __init__(self, api, config):
        self.api = api
        self.config = config
        self.name = "sltest-" + uuid4().hex
        self.path = "/home/" + self.name
        self.jobs = set()
        self.folder_id = None

    def create(self):
        self.api.call("POST", "/auth/create-folder", params={"directory": "/home", "name": self.name})
        self.folder_id = next(d["id"] for d in self.api.tree()["directories"] if d["path"] == self.path and not d["is_deleted"])

    def files(self):
        prefix = self.path + "/"
        return {str(PurePosixPath(f["directory"], f["name"]))[len(prefix):]: f for f in self.api.tree()["files"] if not f["is_deleted"] and (f["directory"] == self.path or f["directory"].startswith(prefix))}

    def wait(self, job, timeout=None):
        deadline = time.monotonic() + (timeout or self.config.get("timeout", 300))
        while time.monotonic() < deadline:
            state = self.api.call("GET", f"/auth/upload-jobs/{job}/status")["status"]
            if state in {"completed", "error", "cancelled"}:
                return state
            time.sleep(1)
        raise CheckFailed("Transfer timed out")

    def finish(self, job):
        require(self.wait(job) == "completed", "Transfer failed or was cancelled")

    def begin_upload(self, name, size):
        job = self.api.call("POST", "/auth/upload", headers={"X-Directory": self.path, "X-File-Name": name, "X-File-Size": str(size)})["job_id"]
        self.jobs.add(job)
        return job

    def send_chunk(self, job, offset, total, block):
        result = self.api.call("PUT", f"/public/upload/{job}/chunk", params={"offset": offset, "total": total}, data=block, headers={"Content-Type": "application/octet-stream"})
        return result["contiguous"]

    def upload(self, name, data):
        job = self.begin_upload(name, len(data))
        for offset in range(0, len(data), 1024 * 1024):
            block = data[offset:offset + 1024 * 1024]
            require(self.send_chunk(job, offset, len(data), block) == offset + len(block), "Upload range acknowledgement mismatch")
        self.finish(job)
        return self.files()[name]

    def import_fixture(self, name):
        fixture = self.config["fixtures"][name]
        params = {"link": fixture["url"], "directory": self.path}
        if fixture.get("selected_files") is not None:
            params["selected_files"] = json.dumps(fixture["selected_files"])
        job = self.api.call("POST", "/auth/upload-link", params=params)["job_id"]
        self.jobs.add(job)
        self.finish(job)
        files = self.files()
        require(set(files) == set(fixture["sha256"]), "Imported file inventory differs from expected paths")
        for path, checksum in fixture["sha256"].items():
            require(digest(self.api.download(files[path]["id"])) == checksum, "Imported file SHA-256 mismatch")

    def cleanup(self):
        # Never delete arbitrary folders or race a job whose termination is unknown.
        for job in self.jobs:
            state = self.api.call("GET", f"/auth/upload-jobs/{job}/status")["status"]
            if state not in {"completed", "error", "cancelled"}:
                self.api.call("POST", f"/auth/upload-jobs/{job}/cancel")
                raise CheckFailed("Cancellation requested; workspace retained for safe manual cleanup")
            self.api.call("DELETE", f"/auth/upload-jobs/{job}")
        if self.folder_id is not None:
            self.api.call("DELETE", f"/auth/directory/{self.folder_id}")
            self.api.call("DELETE", f"/auth/trash/directory/{self.folder_id}")
            require(not any(d["id"] == self.folder_id for d in self.api.tree()["directories"]), "Workspace cleanup failed")


@contextmanager
def live_step(label):
    """Expose each real assertion and retain safe, actionable failure context."""
    start = time.monotonic()
    print(f"  RUN: {label}", flush=True)
    try:
        yield
    except Exception as error:
        detail = str(error) if isinstance(error, CheckFailed) else type(error).__name__
        print(f"  FAIL: {label}: {detail}", file=sys.stderr, flush=True)
        raise CheckFailed(f"{label}: {detail}") from None
    print(f"  PASS: {label} ({time.monotonic() - start:.2f}s)", flush=True)


def verify_zip(data, expected):
    """Check exact file inventory, CRCs and extracted bytes without disk writes."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
        require(len(names) == len(expected) and set(names) == set(expected), "ZIP file inventory mismatch")
        for name, content in expected.items():
            require(archive.read(name) == content, "ZIP extracted bytes mismatch")
        require(archive.testzip() is None, "ZIP CRC verification failed")


def folder_id(w, path):
    return next(d["id"] for d in w.api.tree()["directories"] if d["path"] == path and not d["is_deleted"])


def discord_check(w):
    """Real user workflows, using generated fixtures and the existing test account."""
    api = w.api
    account = w.config["account"]
    data = (bytes(range(256)) * 40960) + b"tail"
    with live_step("Discord readiness and authenticated account metadata"):
        require(api.call("GET", "/public/ready")["ready"], "Discord is not ready")
        baseline = api.call("GET", "/auth/metadata")["storage_used_bytes"]
        api.call("POST", "/auth/login", json={"username": account["username"], "password": uuid4().hex}, expected=401)

    with live_step("Upload 10 MiB + 4 bytes, sign in again and resume the same job"):
        job = w.begin_upload("discord.bin", len(data))
        block_size = 1024 * 1024
        require(w.send_chunk(job, 0, len(data), data[:block_size]) == block_size, "Initial upload acknowledgement mismatch")
        api.logout()
        api.login(account)
        api.call("GET", f"/auth/upload-jobs/{job}/status")
        for offset in range(block_size, len(data), block_size):
            block = data[offset:offset + block_size]
            require(w.send_chunk(job, offset, len(data), block) == offset + len(block), "Resumed upload acknowledgement mismatch")
        w.finish(job)
        f = w.files()["discord.bin"]
        fid = f["id"]
        require(f["size"] == len(data) and f["total_parts"] >= 2, "Expected multiple stored chunks")
        require(api.call("GET", "/auth/metadata")["storage_used_bytes"] == baseline + len(data), "Account storage usage mismatch")

    with live_step("Full download, SHA-256, HEAD and cross-chunk byte range"):
        require(digest(api.download(fid)) == digest(data), "Discord round-trip SHA-256 mismatch")
        token = api.link(fid)
        path = "/public/download/" + token
        body, headers = api.call("HEAD", path, binary=True)
        require(not body and headers.get("Content-Length") == str(len(data)) and headers.get("Accept-Ranges") == "bytes", "Download HEAD metadata mismatch")
        start, end = 10 * 1024 * 1024 - 3, len(data) - 1
        body, headers = api.call("GET", path, expected=206, binary=True, headers={"Range": f"bytes={start}-{end}"})
        require(body == data[start:end+1] and headers.get("Content-Range") == f"bytes {start}-{end}/{len(data)}", "Cross-chunk resume range mismatch")
        body, headers = api.call("GET", path, expected=206, binary=True, headers={"Range": "bytes=-4"})
        require(body == b"tail", "Suffix range mismatch")
        _, headers = api.call("GET", path, expected=416, binary=True, headers={"Range": f"bytes={len(data)}-"})
        require(headers.get("Content-Range") == f"bytes */{len(data)}", "Unsatisfiable range response mismatch")

    with live_step("Text upload, metadata, edit and private preview"):
        original = "StoreLimitless live note\n".encode()
        edited = "Edited live note: café, नमस्ते\n".encode()
        note_name = f"note-{w.name[-8:]}.txt"
        note = w.upload(note_name, original)
        nid = note["id"]
        require(api.download(nid) == original, "Text upload differs")
        api.call("PUT", f"/auth/file/{nid}/content", data=edited, headers={"Content-Type": "text/plain; charset=utf-8"})
        meta = api.call("GET", f"/auth/file/{nid}/metadata")
        require(meta["name"] == note_name and meta["size"] == len(edited), "Edited file metadata mismatch")
        stream = api.call("POST", f"/auth/file/{nid}/private-stream-link")["public_token"]
        body, headers = api.call("GET", "/public/stream/" + stream, binary=True)
        require(body == edited and headers.get("Content-Type", "").startswith("text/plain"), "Private text preview mismatch")
        body, _ = api.call("GET", "/public/stream/" + stream, expected=206, binary=True, headers={"Range": "bytes=0-5"})
        require(body == edited[:6], "Private preview range mismatch")

    with live_step("Audio preview and Media3-style seek with actual WAV bytes"):
        audio = io.BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(1)
            wav.setframerate(8000)
            wav.writeframes(bytes(range(256)) * 4)
        wav_data = audio.getvalue()
        sound = w.upload("sample.wav", wav_data)
        stream = api.call("POST", f"/auth/file/{sound['id']}/private-stream-link")["public_token"]
        path = "/public/stream/" + stream
        player = {"X-StoreLimitless-Player": "media3", "X-StoreLimitless-Playback-Id": uuid4().hex}
        body, headers = api.call("HEAD", path, binary=True, headers=player)
        etag = headers.get("ETag")
        require(not body and etag and headers.get("Content-Length") == str(len(wav_data)) and headers.get("Content-Type", "").startswith("audio/"), "Audio preview metadata mismatch")
        first, headers = api.call("GET", path, expected=206, binary=True, headers={**player, "Range": "bytes=0-43", "If-Range": etag})
        require(first == wav_data[:44] and headers.get("Content-Range") == f"bytes 0-43/{len(wav_data)}", "Audio header range mismatch")
        tail, _ = api.call("GET", path, expected=206, binary=True, headers={**player, "Range": "bytes=-16"})
        require(tail == wav_data[-16:], "Audio seek bytes mismatch")
        body, _ = api.call("GET", path, binary=True, headers={**player, "Range": "bytes=0-43", "If-Range": '"stale-validator"'})
        require(body == wav_data, "Stale If-Range must return the full current file")

    with live_step("Nested folders and cached tree refresh"):
        for parent, name in ((w.path, "incoming"), (w.path, "destination"), (w.path + "/incoming", "sub")):
            api.call("POST", "/auth/create-folder", params={"directory": parent, "name": name})
        incoming = folder_id(w, w.path + "/incoming")
        destination = folder_id(w, w.path + "/destination")
        sub = folder_id(w, w.path + "/incoming/sub")
        refreshed = api.tree(refresh=True)
        require({incoming, destination, sub} <= {d["id"] for d in refreshed["directories"] if not d["is_deleted"]}, "Refreshed directory tree lost a folder")

    with live_step("Copy and rename files; move and rename a nested directory tree"):
        copied = api.call("POST", f"/auth/file/{nid}/copy", json={"directory": w.path + "/incoming/sub"})
        cid = copied["file_id"]
        require(cid != nid and api.download(cid) == edited, "Copied file differs")
        api.call("PATCH", f"/auth/file/{cid}/rename", params={"name": "copy.txt"})
        api.call("PATCH", f"/auth/directory/{incoming}/rename", params={"name": "renamed"})
        api.call("PATCH", f"/auth/directory/{incoming}/move", params={"directory": w.path + "/destination"})
        require(folder_id(w, w.path + "/destination/renamed/sub") == sub, "Nested directory identity changed")
        api.call("PATCH", f"/auth/file/{nid}/move", params={"directory": w.path + "/destination"})
        paths = w.files()
        require(paths[f"destination/{note_name}"]["id"] == nid and paths["destination/renamed/sub/copy.txt"]["id"] == cid, "Moved file paths mismatch")
        require(api.download(nid) == edited and api.download(cid) == edited, "Moved or copied data differs")

    with live_step("Browse and search the real account filesystem"):
        folders, files = api.call("GET", "/auth/directory", params={"directory": w.path + "/destination"})
        require(any(d["id"] == incoming for d in folders) and any(f["id"] == nid for f in files), "Directory listing differs")
        found = api.call("GET", "/auth/search", params={"query": note_name})
        require(any(f["id"] == nid and f["directory"] == w.path + "/destination" for f in found["files"]), "Search did not find moved file")

    # Public requests must really be anonymous; never send the test account token.
    visitor = API(w.config)
    try:
        with live_step("Anonymous access denial and intentional public file/folder shares"):
            visitor.call("GET", "/auth/tree", expected=401)
            share = api.call("POST", f"/auth/file/{nid}/public-link")["share_id"]
            folder_share = api.call("POST", f"/auth/directory/{destination}/public-link")["share_id"]
            public_meta = visitor.call("GET", "/public/metadata/" + share)
            require(public_meta["name"] == note_name and public_meta["size"] == len(edited), "Public file metadata mismatch")
            require(visitor.call("GET", "/public/download/" + share, binary=True)[0] == edited, "Anonymous shared download mismatch")
            manifest = visitor.call("GET", "/public/folder/" + folder_share)
            require({(f["folder_path"], f["name"], f["size"]) for f in manifest["files"]} == {("", note_name, len(edited)), ("renamed/sub", "copy.txt", len(edited))}, "Public folder inventory mismatch")
            require({d["path"] for d in manifest["folders"]} == {"renamed", "renamed/sub"}, "Public folder hierarchy mismatch")

        with live_step("Private selection and public folder ZIP downloads, CRC and range resume"):
            expected = {f"destination/{note_name}": edited, "destination/renamed/sub/copy.txt": edited}
            zip_token = api.call("POST", "/auth/files/zip-link", json={"file_ids": [], "folder_ids": [destination]})["public_token"]
            private_archive, _ = api.call("GET", "/public/download-zip/" + zip_token, binary=True)
            verify_zip(private_archive, expected)
            public_path = "/public/download-zip/folder/" + folder_share
            public_archive, _ = visitor.call("GET", public_path, binary=True)
            verify_zip(public_archive, expected)
            offset = len(public_archive) - 32
            tail, headers = visitor.call("GET", public_path, expected=206, binary=True, headers={"Range": f"bytes={offset}-"})
            require(tail == public_archive[offset:] and headers.get("Content-Range") == f"bytes {offset}-{len(public_archive)-1}/{len(public_archive)}", "ZIP resume mismatch")

        with live_step("File and folder trash, restore, permanent deletion and share visibility"):
            api.call("DELETE", f"/auth/file/{nid}")
            require(f"destination/{note_name}" not in w.files(), "Trashed file remains active")
            visitor.call("GET", "/public/metadata/" + share, expected=404)
            api.call("POST", f"/auth/trash/file/{nid}/restore")
            require(api.download(nid) == edited, "Restored file differs")
            api.call("DELETE", f"/auth/directory/{destination}")
            visitor.call("GET", "/public/folder/" + folder_share, expected=404)
            api.call("POST", f"/auth/trash/directory/{destination}/restore")
            require(api.download(cid) == edited and api.download(nid) == edited, "Restored folder contents differ")
            api.call("DELETE", f"/auth/file/{cid}")
            api.call("DELETE", f"/auth/trash/file/{cid}")
            require(not any(f["id"] == cid for f in api.tree()["files"]), "Permanently deleted file remains in tree")

        with live_step("Session revocation invalidates private links but not intentional public shares"):
            private = api.link(nid)
            api.logout()
            visitor.call("GET", "/public/download/" + private, expected=401)
            visitor.call("GET", "/public/download-zip/" + zip_token, expected=401)
            require(visitor.call("GET", "/public/download/" + share, binary=True)[0] == edited, "Public share failed after logout")
            api.login(account)
    finally:
        visitor.session.close()

    with live_step("Cancel a partial upload and reject additional bytes"):
        job = w.begin_upload("cancelled.bin", 131072)
        require(w.send_chunk(job, 0, 131072, b"a" * 65536) == 65536, "Partial upload acknowledgement mismatch")
        cancelled = api.call("POST", f"/auth/upload-jobs/{job}/cancel")
        require(cancelled["status"] == "cancelled" and w.wait(job) == "cancelled", "Upload did not reach cancelled state")
        api.call("PUT", f"/public/upload/{job}/chunk", params={"offset": 65536, "total": 131072}, data=b"b" * 65536, headers={"Content-Type": "application/octet-stream"}, expected=409)
        require("cancelled.bin" not in w.files(), "Cancelled upload became a saved file")

    with live_step("Clipboard text and binary item persistence and removal"):
        original_items = {item["id"]: item for item in api.call("GET", "/auth/clipboard")["items"]}
        original_ids = set(original_items)
        clipboard_ids = []
        text = "Integration clipboard " + w.name
        file_data = "data:application/octet-stream;base64," + base64.b64encode(b"clipboard test bytes").decode("ascii")
        try:
            for payload, kind, field, value in (({"content": text}, "text", "content", text), ({"file_data": file_data, "name": "live-test.bin", "mime_type": "application/octet-stream"}, "file", "file_data", file_data)):
                item = api.call("POST", "/auth/clipboard", json=payload, expected=201)
                clipboard_ids.append(item["id"])
                require(item["id"] not in original_ids and item["type"] == kind and item[field] == value, "Clipboard write response mismatch")
            items = {item["id"]: item for item in api.call("GET", "/auth/clipboard")["items"]}
            require(original_ids <= set(items) and items[clipboard_ids[0]]["content"] == text and items[clipboard_ids[1]]["file_data"] == file_data, "Clipboard persisted content mismatch")
        finally:
            for item_id in clipboard_ids:
                if item_id not in original_ids:
                    api.call("DELETE", "/auth/clipboard/" + item_id)
        require({item["id"]: item for item in api.call("GET", "/auth/clipboard")["items"]} == original_items, "Clipboard cleanup mismatch")


def ftp_check(w):
    data = b"StoreLimitless FTP integration\n" * 8192
    account = w.config["account"]
    with ftplib.FTP(timeout=30) as rejected:
        rejected.connect("127.0.0.1", w.config.get("ftp_port", 2121))
        try:
            rejected.login(account["username"], uuid4().hex)
        except ftplib.error_perm as error:
            require(str(error).startswith("530"), "Unexpected FTP authentication response")
        else:
            raise CheckFailed("FTP accepted invalid credentials")
    with ftplib.FTP(timeout=30) as ftp:
        ftp.connect("127.0.0.1", w.config.get("ftp_port", 2121))
        ftp.login(account["username"], account["password"])
        ftp.cwd(w.path)
        ftp.storbinary("STOR ftp.bin", io.BytesIO(data))
        require("ftp.bin" in ftp.nlst(), "FTP upload missing from listing")
        ftp.rename("ftp.bin", "renamed.bin")
        out = io.BytesIO()
        ftp.retrbinary("RETR renamed.bin", out.write)
        require(out.getvalue() == data, "FTP download mismatch")
        out = io.BytesIO()
        ftp.retrbinary("RETR renamed.bin", out.write, rest=123)
        require(out.getvalue() == data[123:], "FTP resume mismatch")
    require(w.api.download(w.files()["renamed.bin"]["id"]) == data, "FTP/API storage mismatch")


def database_check(w):
    import psycopg
    import redis
    account = w.config["account"]
    w.api.call("POST", "/auth/login", json={"username": account["username"], "password": uuid4().hex}, expected=401)
    data = b"database integration fixture"
    f = w.upload("database.bin", data)
    fid = f["id"]
    token = w.api.token
    payload = token.split(".")[1]
    jti = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["jti"]
    with psycopg.connect(w.config["postgres_dsn"], connect_timeout=10, options="-c default_transaction_read_only=on -c statement_timeout=10000", autocommit=True) as db, redis.Redis.from_url(w.config["redis_url"], socket_connect_timeout=5, socket_timeout=5) as cache:
        def check_record(name, deleted):
            row = db.execute("SELECT name, size, jsonb_array_length(links), deleted_at IS NOT NULL FROM files WHERE id=%s AND username=%s", (fid, account["username"])).fetchone()
            require(row == (name, len(data), 1, deleted), "PostgreSQL file metadata mismatch")
            cached = json.loads(cache.hget(f"user:{account['username']}:files", str(fid)) or "null")
            require(cached and cached["name"] == name and cached["size"] == len(data) and bool(cached["deleted_at"]) == deleted and len(cached["links"]) == 1, "Redis file metadata mismatch")
        check_record("database.bin", False)
        password_row = db.execute("SELECT password FROM users WHERE username=%s", (account["username"],)).fetchone()
        require(password_row and password_row[0].startswith("$2") and password_row[0] != account["password"], "Stored password is not a bcrypt hash")
        other = API(w.config)
        try:
            other.login(w.config["other_account"])
            other.call("POST", f"/auth/file/{fid}/download-link", expected=404)
        finally:
            other.logout()
            other.session.close()
        w.api.call("PATCH", f"/auth/file/{fid}/rename", params={"name": "renamed.bin"})
        check_record("renamed.bin", False)
        w.api.call("DELETE", f"/auth/file/{fid}")
        check_record("renamed.bin", True)
        w.api.call("POST", f"/auth/trash/file/{fid}/restore")
        w.api.tree(refresh=True)
        check_record("renamed.bin", False)
        require(w.api.download(fid) == data, "Restored file differs")
        w.api.call("POST", "/auth/create-folder", params={"directory": w.path, "name": "nested"})
        nested = w.path + "/nested"
        nested_id = next(d["id"] for d in w.api.tree()["directories"] if d["path"] == nested)
        copied = w.api.call("POST", f"/auth/file/{fid}/copy", json={"directory": nested})["file_id"]
        require(copied != fid and w.api.download(copied) == data, "Copied file differs")
        w.api.call("PATCH", f"/auth/file/{fid}/rename", params={"name": "moved.bin"})
        w.api.call("PATCH", f"/auth/file/{fid}/move", params={"directory": nested})
        check_record("moved.bin", False)
        require(db.execute("SELECT directory_id FROM files WHERE id=%s AND username=%s", (fid, account["username"])).fetchone() == (nested_id,), "PostgreSQL move metadata mismatch")
        require(w.files()["nested/moved.bin"]["id"] == fid, "Cached tree did not reflect move")
        private = w.api.link(fid)
        w.api.logout()
        revoked = db.execute("SELECT revoked_at IS NOT NULL FROM auth_sessions WHERE session_id=%s AND username=%s", (jti, account["username"])).fetchone()
        require(revoked == (True,), "Session revocation was not persisted")
        w.api.call("GET", "/public/download/" + private, expected=401)
        w.api.call("GET", "/auth/tree", expected=401)
        w.api.login(account)


def device_check(config):
    package = config.get("android_package", "com.storelimitless.mobile")
    require(package in {"com.storelimitless.mobile", "com.storelimitless.mobile.debug"}, "Invalid Android package")
    serial = config.get("adb_serial")
    require(isinstance(serial, str) and serial and not serial.startswith("-"), "Set adb_serial for one authorized physical test device")
    def adb(*args):
        result = subprocess.run(["adb", "-s", serial, *args], capture_output=True, text=True, timeout=30)
        require(result.returncode == 0, "ADB command failed")
        return result.stdout.strip()
    require(adb("get-state") == "device", "Android device is not available")
    require(adb("shell", "getprop", "ro.kernel.qemu") != "1" and adb("shell", "getprop", "ro.boot.qemu") != "1", "Physical device required")
    require(adb("shell", "pm", "path", package).startswith("package:"), "StoreLimitless is not installed")
    result = adb("shell", "am", "start", "-W", "-n", package + "/com.storelimitless.mobile.MainActivity")
    require("Status: ok" in result, "Android activity launch failed")
    time.sleep(5)
    require(adb("shell", "pidof", package), "Android process exited after launch")
    activities = adb("shell", "dumpsys", "activity", "activities")
    require(any(package + "/" in line for line in activities.splitlines() if "ResumedActivity" in line), "StoreLimitless is not the foreground activity")


def prepare_accounts(config, names):
    """Provision only the configured disposable accounts before any transfer."""
    created_accounts = []
    for key in ("account", "other_account") if "database" in names else ("account",):
        api = API(config)
        try:
            created = api.ensure_account(config[key])
            if created:
                created_accounts.append((config[key]["username"], api.token))
        finally:
            try:
                api.logout()
            finally:
                api.session.close()
        print(f"PASS: test {key} {'registered' if created else 'reused'} and authenticated", flush=True)
    return created_accounts


def cleanup_dsn(config):
    """Read the local credential module only on an explicitly configured live run."""
    if config.get("cleanup_postgres_dsn"):
        return config["cleanup_postgres_dsn"]
    path = Path(__file__).resolve().parents[2] / "core/utils/env.py"
    require(path.is_file(), "Account cleanup requires local core/utils/env.py or cleanup_postgres_dsn")
    dsn = runpy.run_path(str(path)).get("DATABASE_URL")
    require(isinstance(dsn, str) and dsn.strip(), "Local DATABASE_URL is missing")
    return dsn


def resolve_database_settings(config):
    """Reuse the local database URL and Redis endpoint unless explicitly overridden."""
    dsn = cleanup_dsn(config)
    require(isinstance(dsn, str) and dsn.strip(), "Invalid account cleanup PostgreSQL connection setting")
    config.setdefault("postgres_dsn", dsn)
    config.setdefault("redis_url", DEFAULT_REDIS_URL)
    for key in ("postgres_dsn", "redis_url"):
        require(isinstance(config[key], str) and config[key].strip(), f"Invalid {key} connection setting")
    return dsn


def cleanup_created_account(config, dsn, username, token):
    """Delete only a just-created, logged-out account with no remaining test data."""
    import psycopg
    import redis

    require(re.fullmatch(r"sltest_[A-Za-z0-9_-]{1,25}", username), "Unsafe cleanup username")
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    jti = claims.get("jti")
    require(claims.get("sub") == username and isinstance(jti, str) and jti, "Missing account creation session proof")
    key = f"user:{username}"
    job_keys = (f"upload:user:{username}:jobs", f"upload:user:{username}:batches")
    metadata_keys = (key, key + ":directories", key + ":files")
    with psycopg.connect(dsn, connect_timeout=10, options="-c statement_timeout=10000 -c lock_timeout=5000") as db, redis.Redis.from_url(config.get("redis_url", DEFAULT_REDIS_URL), socket_connect_timeout=5, socket_timeout=5, decode_responses=True) as cache:
        # Lock the user, and prove this is the same database used by the API.
        row = db.execute("SELECT password, first_name, last_name FROM users WHERE username=%s FOR UPDATE", (username,)).fetchone()
        require(row and row[1:] == ("Integration", "Test"), "Cleanup account identity mismatch; retained")
        proof = db.execute("SELECT revoked_at IS NOT NULL FROM auth_sessions WHERE session_id=%s AND username=%s", (jti, username)).fetchone()
        require(proof == (True,), "Cleanup database does not contain the revoked test session; retained")
        active = db.execute("SELECT 1 FROM auth_sessions WHERE username=%s AND revoked_at IS NULL LIMIT 1", (username,)).fetchone()
        require(active is None, "Cleanup account has an active session; retained")
        directories = db.execute("SELECT id, path, deleted_at FROM directories WHERE username=%s FOR UPDATE", (username,)).fetchall()
        require(len(directories) == 1 and directories[0][1:] == ("/home", None), "Cleanup account has remaining directories; retained")
        home = directories[0][0]
        files = db.execute("SELECT name, directory_id FROM files WHERE username=%s FOR UPDATE", (username,)).fetchall()
        require(all(item == (".clipboard.json", home) for item in files), "Cleanup account has remaining files; retained")
        # Never flush Redis or delete keys by wildcard. The cached password hash
        # proves that the configured Redis belongs to the same new account.
        with cache.pipeline() as pipe:
            pipe.watch(*metadata_keys, *job_keys)
            require(pipe.hget(key, "username") == username and pipe.hget(key, "password") == row[0], "Cleanup Redis account identity mismatch; retained")
            require(not any(pipe.scard(k) for k in job_keys), "Cleanup account has queued work; retained")
            db.execute("DELETE FROM files WHERE username=%s AND directory_id=%s AND name=%s", (username, home, ".clipboard.json"))
            db.execute("DELETE FROM directories WHERE username=%s AND id=%s", (username, home))
            deleted = db.execute("DELETE FROM users WHERE username=%s RETURNING username", (username,)).fetchone()
            require(deleted == (username,), "Cleanup account deletion failed")
            # auth_sessions cascades from users. Clear only the proven account's
            # cache before committing; a Redis failure rolls back SQL deletion.
            pipe.multi()
            pipe.delete(*metadata_keys, *job_keys)
            pipe.execute()
        db.commit()


def run_service(config, name):
    api = API(config)
    w = Workspace(api, config)
    try:
        with live_step(f"{name}: authenticate and create isolated workspace"):
            api.login(config["account"])
            w.create()
        if name in PROVIDERS:
            with live_step(f"{name}: import fixture, verify file inventory and SHA-256"):
                w.import_fixture(name)
        else:
            {"discord": discord_check, "ftp": ftp_check, "database": database_check}[name](w)
    finally:
        try:
            if w.folder_id is not None or w.jobs:
                if not api.token:
                    api.login(config["account"])
                with live_step(f"{name}: remove test workspace and terminal jobs"):
                    w.cleanup()
        finally:
            try:
                api.logout()
            finally:
                api.session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", nargs="+", choices=("all", *SERVICES, "device"))
    args = parser.parse_args()
    if len(set(args.service)) != len(args.service) or (len(args.service) > 1 and any(name in {"all", "device"} for name in args.service)):
        parser.error("Select distinct live services; all and device must be used alone")
    device_only = args.service == ["device"]
    try:
        config = load_config()
        names = SERVICES if args.service == ["all"] else tuple(args.service)
        if not device_only:
            validate(config, names)
    except Exception as error:
        print("Integration configuration failed:", str(error) if isinstance(error, CheckFailed) else type(error).__name__, file=sys.stderr)
        return 1
    created_accounts = []
    if not device_only:
        try:
            dsn = resolve_database_settings(config)
            created_accounts = prepare_accounts(config, names)
        except Exception as error:
            print("Test account setup failed:", str(error) if isinstance(error, CheckFailed) else type(error).__name__, file=sys.stderr)
            print("Any partially created test accounts are retained for inspection.", file=sys.stderr)
            return 1
    failures = 0
    for name in names:
        try:
            device_check(config) if name == "device" else run_service(config, name)
            print(f"PASS: live {name}", flush=True)
        except Exception as error:
            failures += 1
            print(f"FAIL: live {name}: {str(error) if isinstance(error, CheckFailed) else type(error).__name__}", file=sys.stderr, flush=True)
    print(f"Live checks: {len(names)} | passed: {len(names)-failures} | failed: {failures}")
    cleanup_failed = False
    if created_accounts and failures:
        print("New test accounts retained because a live check failed; inspect and clean them safely.", file=sys.stderr)
    elif created_accounts:
        for username, token in created_accounts:
            try:
                cleanup_created_account(config, dsn, username, token)
                print("PASS: newly registered test account removed", flush=True)
            except Exception as error:
                cleanup_failed = True
                print("FAIL: test account cleanup:", str(error) if isinstance(error, CheckFailed) else type(error).__name__, file=sys.stderr)
    return int(bool(failures or cleanup_failed))


if __name__ == "__main__":
    sys.exit(main())
