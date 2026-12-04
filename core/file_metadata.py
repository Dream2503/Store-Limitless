"""Best-effort file descriptions from local files or bounded Discord ranges.

No temporary full-file downloads for remote inspection. Text is the exception:
an exact line count necessarily reads all text bytes (within the configured cap).
"""
from __future__ import annotations

import asyncio
import io
import math
import os
import shutil
import struct
import subprocess
import zipfile
from weakref import WeakKeyDictionary
from collections import OrderedDict
from pathlib import Path
from xml.etree import ElementTree

BLOCK = 128 * 1024
DEFAULT_REMOTE_BUDGET = 32 * 1024 * 1024
_LOCAL_SLOTS = WeakKeyDictionary()
_REMOTE_SLOTS = WeakKeyDictionary()


def inspection_slots(table, capacity):
    loop = asyncio.get_running_loop()
    if loop not in table:
        table[loop] = asyncio.Semaphore(capacity)
    return table[loop]
TEXT_EXTENSIONS = set("""txt text log csv tsv json jsonl xml yaml yml toml ini cfg conf env
html htm css scss sass js jsx mjs cjs ts tsx py pyw ipynb c h cc cpp cxx hpp hh hxx rs go java kt kts
swift rb php sh bash zsh fish sql r lua pl pm ex exs erl hrl hs lhs scala sc dart vue svelte
graphql gql proto make cmake dockerfile gitignore editorconfig diff patch properties gradle markdown mdown mkd md
bat cmd ps1 asm s v vhd vhdl tex rst srt vtt ass ssa nim zig sol""".split())
MEDIA_EXTENSIONS = set("mp4 m4v mov mkv webm avi mpeg mpg ts m2ts flv wmv 3gp mp3 m4a aac wav flac ogg opus wma aiff mka".split())
IMAGE_EXTENSIONS = set("png jpg jpeg gif webp bmp tiff tif svg ico avif heic heif".split())
OFFICE_EXTENSIONS = set("docx docm pptx pptm ppsx ppsm doc ppt pps".split())


def kind(name, mime=""):
    ext = Path(name).suffix.lower().lstrip(".")
    mime = (mime or "").lower().split(";")[0]
    if name in {".clipboard.json", ".__folder__"}:
        return None
    if ext == "pdf" or mime == "application/pdf":
        return "pdf"
    if ext in OFFICE_EXTENSIONS:
        return "office"
    if ext in IMAGE_EXTENSIONS or mime.startswith("image/"):
        return "image"
    if ext in MEDIA_EXTENSIONS or mime.startswith(("audio/", "video/")):
        return "media"
    if ext in TEXT_EXTENSIONS or Path(name).name.lower() in {"dockerfile", "makefile", ".gitignore", ".env"} or mime.startswith("text/"):
        return "text"
    return None


def count_label(number, noun):
    return f"{number:,} {noun}" + ("" if number == 1 else "s")


def duration_label(seconds):
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return None
    value = int(seconds + .5)
    return f"{value // 3600:02d}:{value // 60 % 60:02d}:{value % 60:02d}"


def xml_part(archive, name):
    entry = archive.getinfo(name)
    if entry.file_size > 8 * 1024 * 1024:
        raise ValueError("Office metadata too large")
    data = archive.read(entry)
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("Unsupported XML declarations")
    return ElementTree.fromstring(data)


def office_description(stream, ext):
    if ext in {"doc", "ppt", "pps"}:
        import olefile
        with olefile.OleFileIO(stream) as doc:
            if ext == "doc":
                pages = doc.get_metadata().num_pages
                return count_label(pages, "page") + " (saved)" if isinstance(pages, int) and pages > 0 else None
            props = doc.getproperties("\x05DocumentSummaryInformation")
            slides = props.get(7)
            return count_label(slides, "slide") if isinstance(slides, int) and slides > 0 else None
    with zipfile.ZipFile(stream) as archive:
        if ext in {"pptx", "pptm", "ppsx", "ppsm"}:
            root = xml_part(archive, "ppt/presentation.xml")
            listing = root.find("{*}sldIdLst")
            return count_label(sum(node.tag.rsplit("}", 1)[-1] == "sldId" for node in listing), "slide") if listing is not None else None
        root = xml_part(archive, "docProps/app.xml")
        pages = root.find("{*}Pages")
        if pages is not None and (pages.text or "").strip().isdigit():
            n = int(pages.text)
            if n > 0:
                return count_label(n, "page") + " (saved)"
    return None


def text_description(stream):
    head = stream.read(4)
    stream.seek(0)
    encoding = "utf-32" if head.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")) else (
        "utf-16" if head.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    wrapper = io.TextIOWrapper(stream, encoding=encoding, errors="replace", newline=None)
    count = 0
    last = ""
    try:
        while True:
            text = wrapper.read(128 * 1024)
            if not text:
                break
            count += text.count("\n")
            last = text[-1]
        return count_label(count + int(bool(last) and last != "\n"), "line")
    finally:
        wrapper.detach()


def image_description(stream, ext):
    head = stream.read(32)
    width = height = 0
    if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 24:
        width, height = struct.unpack(">II", head[16:24])
    elif head.startswith((b"GIF87a", b"GIF89a")):
        width, height = struct.unpack("<HH", head[6:10])
    elif head.startswith(b"BM") and len(head) >= 26:
        if int.from_bytes(head[14:18], "little") == 12:
            width, height = struct.unpack("<HH", head[18:22])
        else:
            width, height = struct.unpack("<ii", head[18:26])
            height = abs(height)
    elif head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        tag = head[12:16]
        if tag == b"VP8X" and len(head) >= 30:
            width = 1 + int.from_bytes(head[24:27], "little")
            height = 1 + int.from_bytes(head[27:30], "little")
        elif tag == b"VP8L" and head[20:21] == b"\x2f":
            bits = int.from_bytes(head[21:25], "little")
            width, height = (bits & 0x3fff) + 1, ((bits >> 14) & 0x3fff) + 1
        elif tag == b"VP8 " and head[23:26] == b"\x9d\x01\x2a":
            width, height = (n & 0x3fff for n in struct.unpack("<HH", head[26:30]))
    elif head.startswith(b"\xff\xd8"):
        stream.seek(2)
        for _ in range(4096):
            byte = stream.read(1)
            if not byte:
                break
            if byte != b"\xff":
                break
            marker = stream.read(1)
            while marker == b"\xff":
                marker = stream.read(1)
            if not marker or marker in (b"\xda", b"\xd9"):
                break
            code = marker[0]
            if code == 1 or 0xd0 <= code <= 0xd7:
                continue
            length = int.from_bytes(stream.read(2), "big")
            if length < 2:
                break
            if code in {0xc0,0xc1,0xc2,0xc3,0xc5,0xc6,0xc7,0xc9,0xca,0xcb,0xcd,0xce,0xcf}:
                block = stream.read(5)
                height, width = struct.unpack(">HH", block[1:5])
                break
            stream.seek(length - 2, os.SEEK_CUR)
    elif head.startswith((b"II*\x00", b"MM\x00*")):
        order = "<" if head[:2] == b"II" else ">"
        stream.seek(struct.unpack(order+"I", head[4:8])[0])
        entries = struct.unpack(order+"H", stream.read(2))[0]
        dimensions = {}
        for _ in range(min(entries, 4096)):
            entry = stream.read(12)
            tag, typ, count = struct.unpack(order+"HHI", entry[:8])
            if tag in (256,257) and count == 1 and typ in (3,4):
                dimensions[tag] = struct.unpack(order+("H" if typ == 3 else "I"), entry[8:10] if typ == 3 else entry[8:12])[0]
        width, height = dimensions.get(256,0), dimensions.get(257,0)
    elif head.startswith(b"\x00\x00\x01\x00") and len(head) >= 8:
        width, height = head[6] or 256, head[7] or 256
    elif ext == "svg":
        # Only inspect a bounded prefix; do not resolve external XML resources.
        import re
        stream.seek(0)
        text = stream.read(65536).decode("utf-8", "replace")
        tag = re.search(r"<svg\b[^>]*>", text, re.I)
        if tag:
            w = re.search(r'\bwidth\s*=\s*["\'](\d+(?:\.\d+)?)(?:px)?["\']', tag[0])
            h = re.search(r'\bheight\s*=\s*["\'](\d+(?:\.\d+)?)(?:px)?["\']', tag[0])
            if w and h:
                width, height = round(float(w[1])), round(float(h[1]))
            else:
                box = re.search(r'\bviewBox\s*=\s*["\']([^"\']+)["\']', tag[0])
                if box:
                    _, _, w, h = map(float, re.split(r"[\s,]+", box[1].strip()))
                    return f"{w:g} × {h:g} viewBox" if w > 0 and h > 0 else None
    elif ext in {"avif","heic","heif"}:
        # Optional primary image property parser via Pillow when installed.
        pass
    if width > 0 and height > 0:
        return f"{width} × {height} px"
    try:
        from PIL import Image
        stream.seek(0)
        with Image.open(stream) as image:
            width, height = image.size
        if width > 0 and height > 0:
            return f"{width} × {height} px"
    except Exception:
        pass
    return None


def mp4_boxes(stream, start, end):
    pos = start
    for _ in range(10000):
        if pos + 8 > end:
            return
        stream.seek(pos)
        size, tag = struct.unpack(">I4s", stream.read(8))
        header = 8
        if size == 1:
            size = struct.unpack(">Q", stream.read(8))[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield tag, pos + header, pos + size
        pos += size


def mp4_timed_header(stream, start, end):
    stream.seek(start)
    data = stream.read(min(32, end-start))
    if data[:1] == b"\x01" and len(data) >= 32:
        scale, duration = struct.unpack(">IQ", data[20:32])
    elif data[:1] == b"\x00" and len(data) >= 20:
        scale, duration = struct.unpack(">II", data[12:20])
    else:
        return 0, 0
    if duration in (0xffffffff, 0xffffffffffffffff):
        duration = 0
    return scale, duration


def mp4_movie_duration(stream, start, end):
    scale = duration = fragment_duration = 0
    track_durations = []
    for tag, payload, stop in mp4_boxes(stream, start, end):
        if tag == b"mvhd":
            scale, duration = mp4_timed_header(stream, payload, stop)
            if scale and duration:
                return duration / scale
        elif tag == b"mvex":
            for child, offset, limit in mp4_boxes(stream, payload, stop):
                if child == b"mehd":
                    stream.seek(offset)
                    data = stream.read(min(12, limit-offset))
                    if data[:1] == b"\x01" and len(data) >= 12:
                        fragment_duration = struct.unpack(">Q", data[4:12])[0]
                    elif data[:1] == b"\x00" and len(data) >= 8:
                        fragment_duration = struct.unpack(">I", data[4:8])[0]
        elif tag == b"trak":
            for child, offset, limit in mp4_boxes(stream, payload, stop):
                if child != b"mdia":
                    continue
                for atom, data_start, data_end in mp4_boxes(stream, offset, limit):
                    if atom == b"mdhd":
                        ts, td = mp4_timed_header(stream, data_start, data_end)
                        if ts and td:
                            track_durations.append(td / ts)
    if scale and 0 < fragment_duration < 0xffffffffffffffff:
        return fragment_duration / scale
    return max(track_durations, default=None)


def mp4_duration(stream, end):
    for tag, start, stop in mp4_boxes(stream, 0, end):
        if tag == b"moov":
            return mp4_movie_duration(stream, start, stop)
    return None


def recover_mp4_tail(stream, size):
    """Recover a complete terminal movie atom even if the early atom chain is broken.

    Only accept a structurally valid terminal moov containing a movie header and
    at least one track. Do not search random payload bytes for a duration field.
    """
    length = min(size, 2 * 1024 * 1024)
    stream.seek(size-length)
    tail = stream.read(length)
    position = len(tail)
    for _ in range(128):
        position = tail.rfind(b"moov", 0, position)
        if position < 4:
            return None
        start = position-4
        atom_size = struct.unpack(">I",tail[start:position])[0]
        header = 8
        if atom_size == 1:
            if position+12 > len(tail):
                continue
            atom_size = struct.unpack(">Q",tail[position+4:position+12])[0]
            header = 16
        elif atom_size == 0:
            atom_size = len(tail)-start
        if atom_size < header or start+atom_size != len(tail):
            continue
        candidate = io.BytesIO(tail)
        children = {tag for tag, _, _ in mp4_boxes(candidate,start+header,len(tail))}
        if b"mvhd" in children and b"trak" in children:
            return mp4_movie_duration(candidate,start+header,len(tail))
    return None


def vint(stream, keep_marker=False):
    first = stream.read(1)
    if not first or not first[0]:
        raise ValueError("Invalid EBML integer")
    mask = 128
    n = 1
    while not first[0] & mask:
        mask >>= 1
        n += 1
    rest = stream.read(n-1)
    if len(rest) != n-1:
        raise EOFError()
    value = int.from_bytes(first+rest, "big")
    if not keep_marker:
        value ^= 1 << (7*n)
        if value == (1 << (7*n))-1:
            return None
    return value


def mkv_info(stream, end):
    # Segment Info is normally near the beginning. Skip large clusters by size.
    def scan(start, stop, segment=False):
        pos = start
        for _ in range(10000):
            if pos >= stop:
                break
            stream.seek(pos)
            tag, length = vint(stream, True), vint(stream)
            payload = stream.tell()
            limit = stop if length is None else payload+length
            if limit > stop or limit <= pos:
                break
            if tag == 0x18538067 and not segment:
                return scan(payload, limit, True)
            if tag == 0x1549a966 and segment:
                scale, duration = 1000000, None
                while stream.tell() < limit:
                    key, size = vint(stream, True), vint(stream)
                    offset = stream.tell()
                    if size is None or offset+size > limit:
                        break
                    if key == 0x2ad7b1 and 0 < size <= 8:
                        scale = int.from_bytes(stream.read(size), "big")
                    elif key == 0x4489 and size in (4,8):
                        duration = struct.unpack(">f" if size == 4 else ">d", stream.read(size))[0]
                    stream.seek(offset+size)
                return scale, duration*scale/1e9 if duration is not None else None
            if length is None:
                break
            pos = limit
        return None
    return scan(0,end)


def mkv_duration(stream, end):
    info = mkv_info(stream, end)
    return info[1] if info else None


def media_description(stream, ext, size):
    seconds = None
    from core.metadata_probe import container_format
    head = stream.read(4096)
    stream.seek(0)
    detected = container_format(head)
    if detected == "mov" or (detected is None and ext in {"mp4","m4a","m4v","mov","3gp"}):
        seconds = mp4_duration(stream,size)
        if not seconds and detected == "mov":
            seconds = recover_mp4_tail(stream,size)
    elif detected == "matroska" or (detected is None and ext in {"mkv","webm","mka"}):
        seconds = mkv_duration(stream,size)
    elif detected == "avi" or (detected is None and ext == "avi"):
        header = stream.read(min(size, 256*1024))
        index = header.find(b"avih")
        if index >= 0 and len(header) >= index+28:
            micros = int.from_bytes(header[index+8:index+12],"little")
            frames = int.from_bytes(header[index+24:index+28],"little")
            if micros and frames:
                seconds = micros*frames/1e6
    if seconds is None or not math.isfinite(seconds) or seconds <= 0:
        import mutagen
        stream.seek(0)
        info = mutagen.File(stream)
        seconds = getattr(getattr(info,"info",None),"length",None)
    return duration_label(seconds) if seconds is not None and math.isfinite(seconds) and seconds > 0 else None


def describe(stream, name, mime, size):
    category = kind(name,mime)
    ext = Path(name).suffix.lower().lstrip(".")
    stream.seek(0)
    if category == "text":
        return text_description(stream)
    if category == "pdf":
        from pypdf import PdfReader
        reader = PdfReader(stream, strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            return None
        return count_label(len(reader.pages),"page")
    if category == "office":
        return office_description(stream,ext)
    if category == "image":
        return image_description(stream,ext)
    if category == "media":
        return media_description(stream,ext,size)
    return None


async def describe_local(path, name, mime, size):
    if not kind(name,mime):
        return None
    def run():
        try:
            if path.stat().st_size != size:
                return None
            with path.open("rb") as stream:
                result = describe(stream,name,mime,size)
            if result is not None:
                return result
        except Exception:
            pass
        if kind(name,mime) == "media" and shutil.which("ffprobe"):
            try:
                output = subprocess.run(
                    ["ffprobe","-v","error","-protocol_whitelist","file,pipe","-show_entries","format=duration",
                     "-of","default=noprint_wrappers=1:nokey=1",str(path.resolve())],
                    capture_output=True,text=True,timeout=12,check=True,
                )
                return duration_label(float(output.stdout.strip()))
            except Exception:
                pass
        return None
    async with inspection_slots(_LOCAL_SLOTS, 4):
        return await asyncio.to_thread(run)


class RemoteMetadataReader(io.RawIOBase):
    """Seekable bounded reader: map byte offsets into Discord storage parts."""
    def __init__(self, file, loop, budget):
        super().__init__()
        self.file, self.loop, self.budget = file, loop, budget
        self.position = self.received = 0
        self.cache = OrderedDict()
        self.urls = {}
        self.stopped = False
        self.last_read_error = None

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.position
    def seek(self, offset, whence=os.SEEK_SET):
        base = {os.SEEK_SET:0, os.SEEK_CUR:self.position, os.SEEK_END:self.file.size}[whence]
        if base+offset < 0:
            raise ValueError("Negative seek")
        self.position = base+offset
        return self.position

    async def fetch(self, start, end):
        from core.discord_storage import Discord
        result = bytearray()
        while start < end:
            part, offset = divmod(start, Discord.MAX_SIZE)
            length = min(Discord.MAX_SIZE,self.file.size-part*Discord.MAX_SIZE)
            count = min(end-start,length-offset)
            reference, url = self.file.links[part]
            refreshed = []
            def account(_offset, size):
                self.received += size
                if self.received > self.budget:
                    raise OSError("Metadata network budget exceeded")
            from contextlib import aclosing
            async with aclosing(Discord.stream_download_with_cdn(reference,self.urls.get(part,url),length,
                    offset,offset+count-1,refreshed_url=refreshed,on_bytes_received=account)) as iterator:
                async for chunk in iterator:
                    result.extend(chunk)
            if refreshed:
                self.urls[part] = refreshed[0]
            start += count
        return bytes(result)

    def readinto(self, buffer):
        if self.stopped or self.closed:
            raise OSError("Metadata read cancelled")
        remaining = min(len(buffer),max(0,self.file.size-self.position))
        copied = 0
        while copied < remaining:
            if self.stopped:
                raise OSError("Metadata read cancelled")
            start = self.position // BLOCK * BLOCK
            block = self.cache.get(start)
            if block is None:
                end = min(start+BLOCK,self.file.size)
                if self.received+end-start > self.budget:
                    self.last_read_error = "network inspection budget reached"
                    raise OSError("Metadata network budget exceeded")
                future = asyncio.run_coroutine_threadsafe(self.fetch(start,end),self.loop)
                try:
                    block = future.result(timeout=35)
                except BaseException as exc:
                    future.cancel()
                    import re
                    from core.discord_storage import Discord
                    self.last_read_error = f"part {start // Discord.MAX_SIZE + 1}: "
                    causes = []
                    cause = exc
                    for _ in range(4):
                        if cause is None:
                            break
                        label = type(cause).__name__
                        status = getattr(cause, "status", None)
                        if not isinstance(status, int):
                            match = re.search(r"HTTP ([45][0-9]{2})\b", str(cause))
                            status = int(match[1]) if match else None
                        if status is not None:
                            label += f" HTTP {status}"
                        causes.append(label)
                        cause = cause.__cause__
                    self.last_read_error += " / ".join(causes)
                    raise
                if len(block) != end-start:
                    raise OSError("Incomplete metadata range")
                self.cache[start] = block
                if len(self.cache) > 16:
                    self.cache.popitem(last=False)
            else:
                self.cache.move_to_end(start)
            offset = self.position-start
            count = min(remaining-copied,len(block)-offset)
            buffer[copied:copied+count] = block[offset:offset+count]
            copied += count
            self.position += count
        return copied


async def describe_remote(file, budget=DEFAULT_REMOTE_BUDGET, *, diagnostic=None):
    category = kind(file.name,file.type)
    report = diagnostic or (lambda message: None)
    if not category or not file.links_loaded:
        return None
    if category == "text" and file.size > budget:
        report("Text exceeds inspection budget")
        return None
    reader = RemoteMetadataReader(file,asyncio.get_running_loop(),budget)
    def run():
        stream = io.BufferedReader(reader,buffer_size=BLOCK)
        try:
            return describe(stream,file.name,file.type,file.size)
        finally:
            stream.detach()
    async with inspection_slots(_REMOTE_SLOTS, 4):
        try:
            try:
                result = await asyncio.wait_for(asyncio.to_thread(run),timeout=120)
            except asyncio.TimeoutError:
                # The parser thread may still be unwinding; do not share its reader.
                report("Container parser timed out")
                return None
            except Exception as exc:
                report("Container parser: " + type(exc).__name__)
                result = None
            if result is not None:
                return result
            if reader.last_read_error:
                report("Discord range read: " + reader.last_read_error)
            if category == "media" and reader.received < budget:
                from core.metadata_probe import probe_remote_duration
                from core.metadata_probe import container_format
                def identify():
                    reader.seek(0)
                    return container_format(reader.read(4096))
                detected = None
                try:
                    detected = await asyncio.to_thread(identify)
                    report("First-byte container: " + (detected or "unrecognized"))
                    seconds, reason = await probe_remote_duration(reader,file.name,file.type)
                    report(reason)
                except Exception as exc:
                    seconds = None
                    report("Fallback read: " + type(exc).__name__)
                if reader.last_read_error:
                    report("Last range read: " + reader.last_read_error)
                if seconds is not None:
                    return duration_label(seconds)
                if detected == "matroska" and reader.received < budget:
                    def tail_estimate():
                        from core.matroska_tail import estimate_tail_duration
                        stream = io.BufferedReader(reader, buffer_size=BLOCK)
                        try:
                            info = mkv_info(stream, file.size)
                            return estimate_tail_duration(stream, file.size, info[0]) if info else None
                        finally:
                            stream.detach()
                    try:
                        estimate = await asyncio.to_thread(tail_estimate)
                        if estimate is not None:
                            label = duration_label(estimate)
                            if label:
                                report("Estimated duration from final complete Matroska cluster")
                                return "~" + label
                        report("No complete terminal Matroska cluster found")
                    except Exception as exc:
                        report("Matroska tail inspection: " + type(exc).__name__)
                elif detected is None:
                    def inspect_prefix():
                        reader.seek(0)
                        data = reader.read(min(file.size, 1024 * 1024))
                        if not data:
                            return "empty file prefix"
                        if not any(data):
                            return "first inspected MiB is entirely zero-filled"
                        from core.matroska_tail import CLUSTER
                        if data.find(b"\x1a\x45\xdf\xa3", 1) >= 0:
                            return "EBML signature inside prefix, not at file start"
                        if CLUSTER in data:
                            return "Matroska cluster signature present but initial header is missing"
                        return "no recognized media header in inspected prefix"
                    try:
                        report(await asyncio.to_thread(inspect_prefix))
                    except Exception as exc:
                        report("Prefix inspection: " + type(exc).__name__)
            if reader.received >= budget:
                report("Network inspection budget exhausted")
            return None
        finally:
            reader.stopped = True
            report(f"Read {reader.received:,} bytes from Discord")
