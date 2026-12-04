"""Bounded, seekable loopback transport for FFprobe. Never stage a video on disk."""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import uuid
from pathlib import Path


def ffprobe_executable():
    found = shutil.which("ffprobe")
    if found:
        return found
    if os.name == "nt":
        path = Path.home() / "AppData/Local/StoreLimitless/ffmpeg/ffprobe.exe"
        if path.is_file():
            return str(path)
    return None


def media_format(name, mime):
    ext = Path(name).suffix.lower()
    if ext in {".mp4", ".m4a", ".m4v", ".mov", ".3gp", ".3g2"} or mime in {"video/mp4", "audio/mp4", "video/quicktime"}:
        return "mov"
    if ext in {".mkv", ".webm", ".mka"} or mime in {"video/x-matroska", "audio/x-matroska", "video/webm", "audio/webm"}:
        return "matroska"
    if ext == ".avi":
        return "avi"
    if ext in {".ts", ".m2ts"}:
        return "mpegts"
    if ext in {".mpg", ".mpeg"}:
        return "mpeg"
    if ext in {".mp3", ".aac", ".flac", ".wav", ".ogg", ".flv"}:
        return ext[1:]
    if ext == ".opus":
        return "ogg"
    if ext in {".wmv", ".wma"}:
        return "asf"
    return None


def parse_duration(data):
    def positive(value):
        try:
            number = float(value)
            return number if math.isfinite(number) and number > 0 else None
        except (ValueError, TypeError):
            return None
    duration = positive(data.get("format", {}).get("duration"))
    if duration is not None:
        return duration
    values = [positive(item.get("duration")) for item in data.get("streams", [])]
    values = [value for value in values if value is not None]
    return max(values) if values else None


async def probe_remote_duration(reader, name, mime, timeout=90):
    """FFprobe sees a normal seekable HTTP file backed by the SAME byte budget.

    Only a random loopback URL is exposed. A forced demuxer and restricted
    protocol list prevent interpreting arbitrary files as external playlists.
    The request body is streamed in small bounded reads, never materialized.
    """
    from aiohttp import web
    executable = ffprobe_executable()
    if executable is None:
        return None, "ffprobe not installed"
    demuxer = media_format(name, mime)
    if demuxer is None:
        return None, "no safe FFprobe demuxer for format"
    length = reader.file.size
    if length <= 0:
        return None, "empty media file"
    token = uuid.uuid4().hex
    lock = asyncio.Lock()
    failed = None

    async def serve(request):
        nonlocal failed
        start, end = 0, length - 1
        range_header = request.headers.get("Range")
        if range_header:
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", range_header)
            if not match:
                return web.Response(status=416, headers={"Content-Range": f"bytes */{length}"})
            start = int(match[1])
            end = min(end, int(match[2])) if match[2] else end
            if start > end or start >= length:
                return web.Response(status=416, headers={"Content-Range": f"bytes */{length}"})
        headers = {"Accept-Ranges":"bytes", "Content-Length":str(end-start+1),
                   "Content-Type":"application/octet-stream", "Cache-Control":"no-store"}
        if range_header:
            headers["Content-Range"] = f"bytes {start}-{end}/{length}"
        response = web.StreamResponse(status=206 if range_header else 200, headers=headers)
        await response.prepare(request)
        if request.method == "HEAD":
            await response.write_eof()
            return response
        position = start
        try:
            while position <= end:
                async with lock:
                    def read():
                        reader.seek(position)
                        return reader.read(min(128*1024, end-position+1))
                    # A seek can disconnect the old HTTP request while its
                    # blocking reader is still running. Do not release the
                    # cursor lock until that read has actually stopped.
                    task = asyncio.create_task(asyncio.to_thread(read))
                    try:
                        chunk = await asyncio.shield(task)
                    except asyncio.CancelledError:
                        await asyncio.gather(task, return_exceptions=True)
                        raise
                if not chunk:
                    raise OSError("Unexpected end of storage range")
                await response.write(chunk)
                position += len(chunk)
            await response.write_eof()
        except (ConnectionResetError, BrokenPipeError):
            # FFprobe closes a response when it seeks or has enough metadata.
            pass
        except Exception as exc:
            failed = type(exc).__name__
            response.force_close()
            if request.transport is not None:
                request.transport.close()
        return response

    app = web.Application()
    app.router.add_get("/" + token, serve)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2, handler_cancellation=True)
    process = None
    try:
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        env = {k:v for k,v in os.environ.items() if k.lower() not in {"http_proxy","https_proxy","all_proxy"}}
        env["NO_PROXY"] = "127.0.0.1"
        process = await asyncio.create_subprocess_exec(
            executable, "-v", "error", "-protocol_whitelist", "http,tcp",
            "-f", demuxer, "-probesize", "2097152", "-analyzeduration", "3000000",
            "-show_entries", "format=duration:stream=duration", "-of", "json",
            f"http://127.0.0.1:{port}/{token}",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
        )
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout)
        if process.returncode != 0:
            return None, "FFprobe failed" + (f" ({failed})" if failed else "")
        duration = parse_duration(json.loads(stdout))
        return duration, "FFprobe" if duration is not None else "FFprobe found no duration"
    except asyncio.TimeoutError:
        return None, "FFprobe timed out"
    except Exception as exc:
        return None, "FFprobe: " + type(exc).__name__
    finally:
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.communicate()
        await runner.cleanup()
