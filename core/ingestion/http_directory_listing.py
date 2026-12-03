"""Import public HTTP directory-index pages as multi-file folder uploads."""

from __future__ import annotations

from asyncio import Queue, Task, create_task, gather, sleep, to_thread
from collections.abc import AsyncGenerator
from contextlib import aclosing, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from html.parser import HTMLParser
from shutil import which
import os
import re
from time import monotonic
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit
from typing import Any

from requests import Response
from core.ingestion.public_http import get

from backend.database.models import Directory, File
from core.discord_storage import Discord
from core.utils import JsonObject, get_file_mime_type, sanitize_sensitive_urls, write_log
from core.ingestion.sources import ensure_torrent_directory, safe_torrent_component, torrent_relative_parts
from core.transfers.progress import Progress
from core.ingestion.groups import (new_group_id, start_group_member, group_file_slot,
                                   drain_group_members, probe_size)
from core.ingestion.queue import ReservationSizeChanged


MAX_DIRECTORY_PAGES = 200
MAX_DIRECTORY_FILES = 1000
MAX_LISTING_BYTES = 4 * 1024 * 1024
REQUEST_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity"}


@dataclass(frozen=True, slots=True)
class HttpDirectoryEntry:
    """One downloadable file and its path relative to the imported directory."""

    url: str
    relative_parts: tuple[str, ...]
    size: int = 0
    mime_type: str | None = None
    referer: str | None = None


@dataclass(frozen=True, slots=True)
class HttpDirectoryListing:
    """A validated same-origin HTTP directory listing."""

    root_name: str
    entries: tuple[HttpDirectoryEntry, ...]


@dataclass(frozen=True, slots=True)
class _AndroidRenderResponse:
    """Small response adapter matching the Playwright response fields we use."""

    status: int


class _AndroidBhadooPage:
    """Expose the native Android WebView renderer through the small Page API used below."""

    def __init__(self, renderer: object) -> None:
        self._renderer = renderer
        self.url = ""
        self._html = ""
        self._title = ""
        self.pages_scanned = 1

    def goto(self, url: str, *, wait_until: str, timeout: int) -> _AndroidRenderResponse:
        del wait_until, timeout
        raw_result = self._renderer.renderDirectory(url, 15 * 60 * 1000)  # type: ignore[attr-defined]
        try:
            result = json.loads(str(raw_result))
        except (TypeError, ValueError) as error:
            raise OSError("Android WebView returned an invalid directory-rendering response.") from error

        error_message = str(result.get("error") or "").strip()
        status = int(result.get("status") or 0)
        if error_message:
            if status >= 400:
                raise OSError(error_message)
            raise TimeoutError(error_message)

        self.url = str(result.get("url") or url)
        self._title = str(result.get("title") or "")
        self._html = str(result.get("html") or "")
        self.pages_scanned = max(1, int(result.get("pages") or 1))
        if not self._html:
            raise ValueError("Android WebView rendered an empty Bhadoo directory page.")
        if len(self._html.encode("utf-8")) > MAX_LISTING_BYTES:
            raise OSError(
                f"Rendered Bhadoo directory page exceeds the {MAX_LISTING_BYTES // (1024 * 1024)} MiB safety limit."
            )
        return _AndroidRenderResponse(status=status or 200)

    def wait_for_function(self, *args: object, **kwargs: object) -> None:
        # renderDirectory waits for the list and all of its paginated rows natively.
        del args, kwargs

    def evaluate(self, *args: object, **kwargs: object) -> dict[str, object]:
        # All pages have already been loaded by the native JS renderer.
        del args, kwargs
        return {"rows": 0, "page": self.pages_scanned - 1, "next": None}

    def content(self) -> str:
        return self._html

    def title(self) -> str:
        return self._title


class _AnchorParser(HTMLParser):
    """Collect anchor attributes and their readable labels without executing page scripts."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[dict[str, str]] = []
        self._attributes: dict[str, str] | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            self._attributes = {key.lower(): value or "" for key, value in attrs}
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._attributes is not None and data.strip():
            self._text.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._attributes is not None:
            self._attributes["text"] = " ".join(self._text).strip()
            self.links.append(self._attributes)
            self._attributes = None
            self._text = []


class _BhadooRowsParser(HTMLParser):
    """Extract files and folders from both legacy and current Bhadoo row layouts."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, object]] = []
        self._row: dict[str, object] | None = None
        self._row_div_depth = 0
        self._anchor: dict[str, object] | None = None
        self._badge_text: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        attributes = {key.lower(): value or "" for key, value in attrs}

        if lowered == "div":
            classes = set(str(attributes.get("class") or "").split())
            if self._row is None and "list-group-item" in classes:
                self._row = {"name": "", "file_href": "", "download_url": "", "size_text": ""}
                self._row_div_depth = 1
            elif self._row is not None:
                self._row_div_depth += 1

        if lowered == "span" and "badge" in set(str(attributes.get("class") or "").split()):
            self._badge_text = []

        if lowered != "a":
            return

        href = str(attributes.get("href") or "").strip()
        if not href:
            return

        classes = set(str(attributes.get("class") or "").split())
        path = urlsplit(href).path

        # Current Bhadoo renders folders as standalone anchors directly inside
        # #list, rather than wrapping them in a .list-group-item div.
        if self._row is None:
            if "list-group-item" in classes and path.endswith("/"):
                self._anchor = {
                    "href": href,
                    "is_name": True,
                    "is_folder": True,
                    "text": [],
                }
            return

        query_items = parse_qsl(urlsplit(href).query, keep_blank_values=True)
        is_view_link = any(
            key.casefold() == "a" and value.casefold() == "view"
            for key, value in query_items
        )
        self._anchor = {
            "href": href,
            "is_name": "countitems" in classes or "list-group-item-action" in classes or is_view_link,
            "is_folder": False,
            "text": [],
        }

        # Older Bhadoo versions use download.aspx. Current versions expose a
        # normal path-based download link beside the filename's ?a=view link.
        if "download.aspx" in path.casefold():
            self._row["download_url"] = href
        elif is_view_link or path.endswith("/"):
            self._row["file_href"] = href
        elif self._row.get("file_href") and not self._row.get("download_url"):
            self._row["download_url"] = href

    def handle_data(self, data: str) -> None:
        if self._anchor is not None and data.strip() and self._badge_text is None:
            anchor_text = self._anchor.get("text")
            if isinstance(anchor_text, list):
                anchor_text.append(data.strip())
        if self._badge_text is not None and data.strip():
            self._badge_text.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered == "a" and self._anchor is not None:
            text = " ".join(str(part) for part in self._anchor.get("text", []) if str(part))
            href = str(self._anchor.get("href") or "")

            if self._row is None and self._anchor.get("is_folder"):
                self.rows.append({
                    "name": text,
                    "file_href": href,
                    "download_url": "",
                    "size_text": "",
                })
            elif self._row is not None:
                if self._anchor.get("is_name") and text:
                    self._row["name"] = text
                elif href and not self._row.get("file_href"):
                    self._row["file_href"] = href

            self._anchor = None

        elif lowered == "span" and self._badge_text is not None:
            if self._row is not None:
                self._row["size_text"] = " ".join(self._badge_text)
            self._badge_text = None

        elif lowered == "div" and self._row is not None:
            self._row_div_depth -= 1
            if self._row_div_depth <= 0:
                self.rows.append(self._row)
                self._row = None
                self._row_div_depth = 0
                self._anchor = None
                self._badge_text = None

def _parse_listing_size(value: object) -> int:
    """Convert visible directory-listing sizes such as 239.55 MB into bytes."""

    match = re.search(r"([0-9]+(?:[.,][0-9]+)?)\s*(bytes?|[kmgtpe]?i?b)\b", str(value or ""), re.IGNORECASE)
    if match is None:
        return 0
    try:
        amount = float(match.group(1).replace(",", "."))
    except ValueError:
        return 0
    unit = match.group(2).casefold()
    powers = {"byte": 0, "bytes": 0, "b": 0, "kb": 1, "kib": 1, "mb": 2, "mib": 2, "gb": 3, "gib": 3, "tb": 4, "tib": 4, "pb": 5, "pib": 5, "eb": 6, "eib": 6}
    base = 1024 if unit.endswith("ib") else 1000
    return max(0, int(amount * (base ** powers.get(unit, 0))))

def _is_same_origin(left: str, right: str) -> bool:
    """Compare scheme, hostname, and effective port for two HTTP URLs."""

    def origin_parts(value: str) -> tuple[str, str, int | None]:
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        port = parsed.port or (443 if scheme == "https" else 80)
        return scheme, (parsed.hostname or "").lower(), port

    return origin_parts(left) == origin_parts(right)


def _clean_http_url(value: str) -> str:
    """Reject non-HTTP URLs and strip fragments from an index-provided link."""

    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("The directory contains a link that is not an HTTP(S) URL")
    if parsed.username or parsed.password:
        raise ValueError("Directory links containing embedded credentials are not supported")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))


def _read_html(response: Response) -> str:
    """Read a bounded HTML listing response."""

    body = bytearray()
    for chunk in response.iter_content(chunk_size=64 * 1024):
        if not chunk:
            continue
        body.extend(chunk)
        if len(body) > MAX_LISTING_BYTES:
            raise OSError(f"Directory listing page exceeds the {MAX_LISTING_BYTES // (1024 * 1024)} MiB safety limit")
    encoding = response.encoding or "utf-8"
    return bytes(body).decode(encoding, errors="replace")


def _is_html_listing(response: Response) -> bool:
    """Recognize HTML listing pages while leaving ordinary downloads untouched."""

    disposition = response.headers.get("Content-Disposition", "").lower()
    if "attachment" in disposition:
        return False
    content_type = response.headers.get("Content-Type", "").lower()
    return "text/html" in content_type or "application/xhtml+xml" in content_type


def _directory_page_url(value: str) -> str:
    """Ensure a directory URL ends in a slash for relative-link resolution."""

    parsed = urlsplit(value)
    path = parsed.path if parsed.path.endswith("/") else f"{parsed.path}/"
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def _extract_page_entries(
        page_url: str,
        root_path: str,
        parser: _AnchorParser,
) -> tuple[list[tuple[str, tuple[str, ...]]], list[str]]:
    """Resolve safe file links and same-origin subdirectories from one listing page."""

    files: list[tuple[str, tuple[str, ...]]] = []
    directories: list[str] = []
    root_prefix = root_path if root_path.endswith("/") else f"{root_path}/"
    page_path = unquote(urlsplit(page_url).path)
    current_relative = page_path[len(root_prefix):] if page_path.startswith(root_prefix) else ""
    current_directory_parts = tuple(
        safe_torrent_component(part) for part in current_relative.split("/") if part
    )

    for attributes in parser.links:
        href = str(attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
            continue

        try:
            candidate = _clean_http_url(urljoin(page_url, href))
        except ValueError:
            continue

        parsed = urlsplit(candidate)
        decoded_path = unquote(parsed.path)
        same_origin = _is_same_origin(page_url, candidate)
        hint = " ".join((
            attributes.get("class", ""),
            attributes.get("title", ""),
            attributes.get("aria-label", ""),
            attributes.get("data-type", ""),
        )).casefold()
        is_directory = parsed.path.endswith("/") or bool(re.search(r"\b(folder|directory)\b", hint))
        download_name = str(attributes.get("download") or "").strip()
        usable_download_name = download_name if download_name.lower() not in {"true", "download"} else ""

        # Standard directory indexes expose file and folder paths beneath the
        # current URL. This is the preferred form because the path itself carries
        # the nested directory structure.
        if same_origin and decoded_path.startswith(root_prefix):
            relative_value = decoded_path[len(root_prefix):]
            relative_parts_raw = tuple(part for part in relative_value.split("/") if part)
            if not relative_parts_raw or any(part in {".", ".."} or "\\x00" in part for part in relative_parts_raw):
                continue

            try:
                relative_parts = tuple(
                    safe_torrent_component(part)
                    for part in torrent_relative_parts("/".join(relative_parts_raw))
                )
            except ValueError:
                continue

            if is_directory:
                directories.append(_directory_page_url(candidate))
                continue

            if usable_download_name:
                try:
                    relative_parts = (*relative_parts[:-1], safe_torrent_component(usable_download_name))
                except ValueError:
                    pass
            files.append((candidate, relative_parts))
            continue

        # Some indexes point a filename anchor at a separate download host or
        # endpoint. Accept those only when the anchor explicitly identifies a
        # filename, then place it beside the current listing directory.
        if is_directory:
            continue
        text_name = str(attributes.get("text") or "").strip()
        url_leaf = unquote(decoded_path.rstrip("/").rsplit("/", 1)[-1])
        candidate_name = usable_download_name or text_name
        if not re.search(r"\.[A-Za-z0-9]{1,12}$", candidate_name):
            candidate_name = url_leaf if re.search(r"\.[A-Za-z0-9]{1,12}$", url_leaf) else ""
        if not candidate_name:
            continue

        try:
            relative_parts = (*current_directory_parts, safe_torrent_component(candidate_name))
        except ValueError:
            continue
        files.append((candidate, relative_parts))

    return files, directories

def _browser_executable() -> str | None:
    """Find an installed Chromium-family browser before using Playwright's managed one."""

    for name in (
        "chromium",
        "chromium-browser",
        "google-chrome-stable",
        "google-chrome",
        "chrome",
        "msedge",
        "microsoft-edge",
    ):
        executable = which(name)
        if executable:
            return executable

    candidates = []
    if os.name == "nt":
        for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.environ.get(variable)
            if root:
                candidates.extend((
                    os.path.join(root, "Google", "Chrome", "Application", "chrome.exe"),
                    os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"),
                ))
    elif os.uname().sysname == "Darwin":
        candidates.extend((
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ))
    return next((candidate for candidate in candidates if os.path.isfile(candidate)), None)


def _inspect_bhadoo_html_directory_sync(link: str) -> HttpDirectoryListing:
    """Render Bhadoo's real page and extract its client-populated file rows."""

    android_runtime = (
        os.environ.get("STORELIMITLESS_ANDROID_RUNTIME") == "1"
        or "ANDROID_ARGUMENT" in os.environ
    )
    android_renderer: object | None = None
    setup_error: Exception | None = None

    if android_runtime:
        try:
            from mobile_runtime import get_android_directory_renderer

            android_renderer = get_android_directory_renderer()
        except Exception as error:
            raise RuntimeError(
                "The Android WebView directory renderer is not available. Reopen StoreLimitless and retry."
            ) from error
        PlaywrightTimeoutError = TimeoutError
        playwright_context: Any = nullcontext(None)
    else:
        from core.ingestion.browser import ensure_playwright_chromium

        try:
            ensure_playwright_chromium()
        except Exception as error:
            setup_error = error
            if _browser_executable() is None:
                raise RuntimeError(
                    "StoreLimitless could not prepare a launchable Playwright Chromium browser on this host. "
                    "The browser download may have completed, but the host's Chromium headless runtime "
                    "dependencies or browser process still failed validation. Check the server log for the "
                    f"dependency-repair and launch-retry details. Details: {error}"
                ) from error

        try:
            from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
            from playwright.sync_api import sync_playwright
        except ImportError as error:
            raise RuntimeError(
                "The desktop server build is missing the Playwright Python package. "
                "Rebuild it with the current requirements and PyInstaller spec."
            ) from error
        playwright_context = sync_playwright()

    requested = _clean_http_url(link)
    requested_parts = urlsplit(requested)
    root_path = unquote(requested_parts.path)
    if not re.match(r"^/\d+:/", root_path) or not root_path.endswith("/"):
        raise ValueError("Not a Bhadoo GDIndex folder URL")
    root_prefix = root_path if root_path.endswith("/") else f"{root_path}/"
    root_name = safe_torrent_component(root_path.rstrip("/").rsplit("/", 1)[-1] or "Google Drive")

    browser_args = ["--disable-dev-shm-usage", "--disable-background-networking", "--disable-features=Translate,BackForwardCache"]
    if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0:
        browser_args.append("--no-sandbox")

    pending: list[tuple[str, tuple[str, ...]]] = [(requested, ())]
    visited: set[str] = set()
    entries: dict[tuple[str, ...], HttpDirectoryEntry] = {}
    pages_scanned = 0

    browser = None
    with playwright_context as playwright:
        if android_runtime:
            if android_renderer is None:
                raise RuntimeError("The Android WebView directory renderer was not initialized.")
            page = _AndroidBhadooPage(android_renderer)
        else:
            if playwright is None:
                raise RuntimeError("Playwright did not initialize for the desktop directory renderer.")
            managed_executable = playwright.chromium.executable_path
            system_executable = _browser_executable()
            from core.utils.process_env import host_process_env

            launch_options: dict[str, object] = {"headless": True, "args": browser_args,
                                                 "env": host_process_env()}
            # Prefer Playwright's browser revision to avoid DevTools protocol mismatches.
            if setup_error is not None and system_executable:
                launch_options["executable_path"] = system_executable
            elif not os.path.isfile(managed_executable):
                if system_executable:
                    launch_options["executable_path"] = system_executable
                else:
                    raise RuntimeError(
                        "Playwright Chromium could not be installed automatically and no system Chromium was found. "
                        f"Details: {setup_error or 'managed Chromium executable is missing'}"
                    )

            try:
                browser = playwright.chromium.launch(**launch_options)
            except Exception as error:
                executable = str(launch_options.get("executable_path") or managed_executable)
                raise RuntimeError(
                    f"Could not start the Chromium browser at {executable!r}. "
                    "StoreLimitless installs the managed browser automatically; check the server log for "
                    "missing Linux system libraries or a browser installation error."
                ) from error

            context = browser.new_context(
                accept_downloads=False,
                ignore_https_errors=False,
                service_workers="block",
                viewport={"width": 1440, "height": 1000},
            )
            from core.ingestion.public_http import validate_public_url
            def filter_request(route):
                try:
                    validate_public_url(route.request.url)
                except (ValueError, OSError):
                    route.abort()
                else:
                    route.continue_()
            context.route("**/*", filter_request)
            page = context.new_page()
            page.set_default_timeout(45000)
            page.set_default_navigation_timeout(60000)

        try:
            while pending:
                directory_url, parent_parts = pending.pop(0)
                page_key = urlunsplit((
                    urlsplit(directory_url).scheme,
                    urlsplit(directory_url).netloc,
                    unquote(urlsplit(directory_url).path),
                    "",
                    "",
                ))
                if page_key in visited:
                    continue
                visited.add(page_key)
                if pages_scanned >= MAX_DIRECTORY_PAGES:
                    raise OSError(f"Bhadoo folder contains more than {MAX_DIRECTORY_PAGES} rendered listing pages")

                from core.ingestion.public_http import validate_public_url
                validate_public_url(directory_url)
                response = page.goto(directory_url, wait_until="domcontentloaded", timeout=60000)
                if response is not None and response.status >= 400:
                    raise OSError(f"Bhadoo directory page returned HTTP {response.status}: {directory_url}")

                final_url = _clean_http_url(page.url)
                if not _is_same_origin(requested, final_url):
                    raise OSError("The Bhadoo page redirected to another host; refusing to render it")
                final_path = unquote(urlsplit(final_url).path)
                if not final_path.startswith(root_prefix):
                    raise OSError("The Bhadoo page redirected outside the submitted folder")

                try:
                    page.wait_for_function(
                        """() => {
                            const list = document.querySelector('#list');
                            if (!list) return false;
                            if (list.querySelector('.list-group-item')) return true;
                            return Boolean(list.querySelector('.alert-danger'));
                        }""",
                        timeout=45000,
                    )
                except PlaywrightTimeoutError as error:
                    title = (page.title() or "").strip()
                    raise TimeoutError(
                        f"The directory page did not finish rendering its file list{f' ({title})' if title else ''}. "
                        "Check whether the source site is reachable or requires a browser login."
                    ) from error

                # Count the first rendered page, then drive the site's own scroll loader.
                # This executes the same JavaScript request path as a real browser visitor.
                pages_scanned += max(1, int(getattr(page, "pages_scanned", 1)))
                while True:
                    state = page.evaluate(
                        """() => {
                            const list = document.querySelector('#list');
                            const jq = window.jQuery;
                            if (!list || !jq) return {rows: 0, page: -1, next: '__unavailable__'};
                            const wrapped = jq(list);
                            return {
                                rows: list.querySelectorAll('.list-group-item').length,
                                page: Number(wrapped.data('curPageIndex') ?? 0),
                                next: wrapped.data('nextPageToken'),
                                loading: Boolean(document.querySelector('#spinner')),
                            };
                        }"""
                    )
                    if state.get("next") is None or state.get("next") == "__unavailable__":
                        break
                    if pages_scanned >= MAX_DIRECTORY_PAGES:
                        raise OSError(f"Bhadoo folder contains more than {MAX_DIRECTORY_PAGES} rendered listing pages")

                    current_page = int(state.get("page") or 0)
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight); window.dispatchEvent(new Event('scroll'));")
                    try:
                        page.wait_for_function(
                            """(previousPage) => {
                                const list = document.querySelector('#list');
                                const jq = window.jQuery;
                                if (!list || !jq) return false;
                                const wrapped = jq(list);
                                return Number(wrapped.data('curPageIndex') ?? 0) > previousPage
                                    || wrapped.data('nextPageToken') === null;
                            }""",
                            arg=current_page,
                            timeout=20000,
                        )
                    except PlaywrightTimeoutError as error:
                        raise TimeoutError(
                            "Bhadoo stopped responding while loading the next directory page."
                        ) from error
                    page.wait_for_function("!document.querySelector('#spinner')", timeout=20000)
                    pages_scanned += 1

                html_text = page.content()
                parser = _BhadooRowsParser()
                parser.feed(html_text)
                parser.close()

                for row in parser.rows:
                    raw_name = str(row.get("name") or "").strip()
                    raw_href = str(row.get("file_href") or "").strip()
                    raw_download = str(row.get("download_url") or "").strip()
                    if not raw_name and raw_href:
                        raw_name = unquote(urlsplit(urljoin(directory_url, raw_href)).path.rstrip("/").rsplit("/", 1)[-1])
                    if not raw_name or raw_name in {".", ".."}:
                        continue

                    is_directory = bool(raw_href) and urlsplit(urljoin(directory_url, raw_href)).path.endswith("/") and not raw_download
                    try:
                        safe_name = safe_torrent_component(raw_name)
                    except ValueError:
                        continue
                    relative_parts = (*parent_parts, safe_name)

                    if is_directory:
                        child_url = _clean_http_url(urljoin(directory_url, raw_href))
                        child_path = unquote(urlsplit(child_url).path)
                        if not _is_same_origin(requested, child_url) or not child_path.startswith(root_prefix):
                            continue
                        pending.append((_directory_page_url(child_url), relative_parts))
                        continue

                    # Current Bhadoo file rows expose a view link (?a=view) and,
                    # when enabled, a separate path-based download link. If the
                    # download button is hidden, the same file path without the
                    # view query is still the direct download endpoint.
                    if not raw_download and raw_href:
                        view_url = urljoin(directory_url, raw_href)
                        view_parts = urlsplit(view_url)
                        query_items = [
                            (key, value)
                            for key, value in parse_qsl(view_parts.query, keep_blank_values=True)
                            if key.casefold() != "a"
                        ]
                        if any(
                            key.casefold() == "a" and value.casefold() == "view"
                            for key, value in parse_qsl(view_parts.query, keep_blank_values=True)
                        ):
                            raw_download = urlunsplit((
                                view_parts.scheme,
                                view_parts.netloc,
                                view_parts.path,
                                urlencode(query_items),
                                "",
                            ))
                    if not raw_download:
                        continue
                    download_url = _clean_http_url(urljoin(directory_url, raw_download))
                    if not _is_same_origin(requested, download_url):
                        continue

                    download_path = unquote(urlsplit(download_url).path)
                    if "download.aspx" not in download_path.casefold():
                        # Current Bhadoo serves a file directly at its path. Only
                        # accept paths beneath the submitted folder and current
                        # listing directory; do not mistake another folder/page
                        # on the same origin for a downloadable file.
                        current_directory_path = unquote(urlsplit(directory_url).path)
                        if (
                            download_path.endswith("/")
                            or not download_path.startswith(root_prefix)
                            or not download_path.startswith(current_directory_path)
                        ):
                            continue

                    entries.setdefault(
                        relative_parts,
                        HttpDirectoryEntry(
                            download_url,
                            relative_parts,
                            _parse_listing_size(row.get("size_text")),
                            None,
                            directory_url,
                        ),
                    )
                    if len(entries) > MAX_DIRECTORY_FILES:
                        raise OSError(f"Bhadoo folder contains more than {MAX_DIRECTORY_FILES} files")

            if not entries:
                raise ValueError(
                    "The browser rendered the Bhadoo page, but its file list contained no downloadable rows. "
                    "The source may require authentication or use an unsupported listing layout."
                )

            ordered_entries = tuple(sorted(entries.values(), key=lambda entry: (entry.relative_parts, entry.url)))
            return HttpDirectoryListing(root_name=root_name, entries=ordered_entries)
        finally:
            if browser is not None:
                browser.close()

def _inspect_http_directory_sync(link: str) -> tuple[HttpDirectoryListing | None, Response | None]:
    """Inspect a trailing-slash URL; return an open response for direct-file fallbacks."""

    requested = _clean_http_url(link)
    requested_parts = urlsplit(requested)
    requested_path = unquote(requested_parts.path)
    if not requested_path.endswith("/"):
        return None, None

    response = get(
        requested,
        stream=True,
        allow_redirects=True,
        headers=REQUEST_HEADERS,
        timeout=(30, 60),
    )
    try:
        response.raise_for_status()
        if not _is_html_listing(response):
            return None, response

        page_url = _clean_http_url(response.url)
        if not _is_same_origin(requested, page_url):
            raise OSError("The directory listing redirected to another host; refusing to crawl it")
        final_path = unquote(urlsplit(page_url).path)
        if final_path.startswith(requested_path) or final_path.rstrip("/") == requested_path.rstrip("/"):
            root_path = requested_path
        else:
            raise OSError("The directory listing redirected outside the submitted folder")

        root_name_source = requested_path.rstrip("/").rsplit("/", 1)[-1]
        root_name = safe_torrent_component(unquote(root_name_source) or (urlsplit(page_url).hostname or "HTTP directory"))
        response.encoding = response.encoding or "utf-8"
        root_html = _read_html(response)
        response.close()

        parser = _AnchorParser()
        parser.feed(root_html)
        parser.close()

        first_page_url = _directory_page_url(urlunsplit((
            urlsplit(page_url).scheme,
            urlsplit(page_url).netloc,
            requested_parts.path,
            requested_parts.query,
            "",
        )))
        pending_directories = [first_page_url]
        visited_pages: set[str] = set()
        entries: dict[tuple[str, ...], HttpDirectoryEntry] = {}
        pages_scanned = 0

        def add_page_links(current_page: str, current_parser: _AnchorParser) -> None:
            file_links, directory_links = _extract_page_entries(current_page, root_path, current_parser)
            for file_url, relative_parts in file_links:
                # A listing can expose the same object through both a filename and
                # a separate download anchor. Import one entry per relative path.
                entries.setdefault(relative_parts, HttpDirectoryEntry(file_url, relative_parts))
                if len(entries) > MAX_DIRECTORY_FILES:
                    raise OSError(f"HTTP directory contains more than {MAX_DIRECTORY_FILES} files")
            for directory_url in directory_links:
                parsed_directory = urlsplit(directory_url)
                key = urlunsplit((
                    parsed_directory.scheme,
                    parsed_directory.netloc,
                    unquote(parsed_directory.path),
                    "",
                    "",
                ))
                if key not in visited_pages and key not in {
                    urlunsplit((urlsplit(value).scheme, urlsplit(value).netloc, unquote(urlsplit(value).path), "", ""))
                    for value in pending_directories
                }:
                    pending_directories.append(directory_url)

        add_page_links(first_page_url, parser)
        visited_pages.add(urlunsplit((
            urlsplit(first_page_url).scheme,
            urlsplit(first_page_url).netloc,
            unquote(urlsplit(first_page_url).path),
            "",
            "",
        )))
        pages_scanned += 1

        while pending_directories:
            directory_url = pending_directories.pop(0)
            parsed_directory = urlsplit(directory_url)
            page_key = urlunsplit((
                parsed_directory.scheme,
                parsed_directory.netloc,
                unquote(parsed_directory.path),
                "",
                "",
            ))
            if page_key in visited_pages:
                continue
            if pages_scanned >= MAX_DIRECTORY_PAGES:
                raise OSError(f"HTTP directory contains more than {MAX_DIRECTORY_PAGES} subdirectories")
            visited_pages.add(page_key)

            child_response = get(
                directory_url,
                stream=True,
                allow_redirects=True,
                headers=REQUEST_HEADERS,
                timeout=(30, 60),
            )
            try:
                child_response.raise_for_status()
                if not _is_html_listing(child_response):
                    raise OSError(f"Directory entry {directory_url} did not return an HTML listing")
                child_final_url = _clean_http_url(child_response.url)
                if not _is_same_origin(requested, child_final_url):
                    raise OSError("A nested directory redirected to another host; refusing to crawl it")
                child_requested_parts = urlsplit(directory_url)
                child_requested_path = unquote(child_requested_parts.path)
                child_final_path = unquote(urlsplit(child_final_url).path)
                if not child_final_path.startswith(root_path):
                    raise OSError("A nested directory redirected outside the submitted folder")
                if not (
                    child_final_path.startswith(child_requested_path)
                    or child_final_path.rstrip("/") == child_requested_path.rstrip("/")
                ):
                    raise OSError("A nested directory redirected outside its own path")
                child_page_url = _directory_page_url(urlunsplit((
                    urlsplit(child_final_url).scheme,
                    urlsplit(child_final_url).netloc,
                    child_requested_parts.path,
                    child_requested_parts.query,
                    "",
                )))
                child_response.encoding = child_response.encoding or "utf-8"
                child_html = _read_html(child_response)
            finally:
                child_response.close()

            child_parser = _AnchorParser()
            child_parser.feed(child_html)
            child_parser.close()
            add_page_links(child_page_url, child_parser)
            pages_scanned += 1

        if not entries:
            raise ValueError(
                "The URL returned an HTML page, but no downloadable files were found inside its directory listing"
            )

        ordered_entries = tuple(sorted(entries.values(), key=lambda entry: (entry.relative_parts, entry.url)))
        return HttpDirectoryListing(root_name=root_name, entries=ordered_entries), None

    except Exception:
        response.close()
        raise


async def inspect_http_directory(link: str) -> tuple[HttpDirectoryListing | None, Response | None]:
    """Inspect supported HTTP directory indexes without probing normal file URLs."""

    parsed = urlsplit(str(link or "").strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.path.endswith("/"):
        return None, None
    if re.match(r"^/\d+:/", unquote(parsed.path)):
        listing = await to_thread(_inspect_bhadoo_html_directory_sync, link)
        return listing, None
    return await to_thread(_inspect_http_directory_sync, link)


