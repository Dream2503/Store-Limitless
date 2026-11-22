"""Import public HTTP directory-index pages as multi-file folder uploads."""

from __future__ import annotations

from asyncio import Queue, Task, create_task, gather, sleep, to_thread
from base64 import b64decode
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from shutil import which
import json
import os
import re
from time import monotonic
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

from requests import Response, Session, get

from backend.database.models import Directory, File
from core.data_center import DataCenter
from core.utils import JsonObject, get_file_mime_type, sanitize_sensitive_urls, write_log
from core.utils.download_utils import ensure_torrent_directory, safe_torrent_component, torrent_relative_parts
from core.utils.progress import Progress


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
    """Extract filenames, sizes and signed download links from rendered Bhadoo file rows."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, object]] = []
        self._row: dict[str, object] | None = None
        self._row_div_depth = 0
        self._anchor: dict[str, object] | None = None
        self._badge_text: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key.lower(): value or "" for key, value in attrs}
        if tag.lower() == "div":
            classes = set(str(attributes.get("class") or "").split())
            if self._row is None and "list-group-item" in classes:
                self._row = {"name": "", "file_href": "", "download_url": "", "size_text": ""}
                self._row_div_depth = 1
            elif self._row is not None:
                self._row_div_depth += 1

        if self._row is None:
            return

        if tag.lower() == "input":
            value = str(attributes.get("value") or "").strip()
            if value and not self._row.get("download_url"):
                self._row["download_url"] = value
        elif tag.lower() == "a":
            href = str(attributes.get("href") or "").strip()
            classes = set(str(attributes.get("class") or "").split())
            self._anchor = {"href": href, "is_name": "countitems" in classes, "text": []}
            if href and "download.aspx" in urlsplit(href).path.lower():
                self._row["download_url"] = href
            elif href and ("?a=view" in href or href.rstrip("/").endswith("/")):
                self._row["file_href"] = href
        elif tag.lower() == "span" and "badge" in set(str(attributes.get("class") or "").split()):
            self._badge_text = []

    def handle_data(self, data: str) -> None:
        if self._anchor is not None and data.strip():
            cast_text = self._anchor.get("text")
            if isinstance(cast_text, list):
                cast_text.append(data.strip())
        if self._badge_text is not None and data.strip():
            self._badge_text.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered == "a" and self._anchor is not None:
            text = " ".join(str(part) for part in self._anchor.get("text", []) if str(part))
            if self._anchor.get("is_name") and text and self._row is not None:
                self._row["name"] = text
            elif self._row is not None and self._anchor.get("href") and not self._row.get("file_href"):
                self._row["file_href"] = str(self._anchor.get("href") or "")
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
    return max(0, int(amount * (1000 ** powers.get(unit, 0))))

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

BHADOO_WRAPPER_PREFIX = "Y29kZWlzcHJvdGVjdGVk"
BHADOO_WRAPPER_SUFFIX = "YmFzZTY0aXNleGNsdWRlZA=="
BHADOO_FOLDER_MIME = "application/vnd.google-apps.folder"


def _decode_bhadoo_response(body: str) -> dict[str, object]:
    """Decode the reversed Base64 envelope used by Bhadoo GDIndex workers."""

    wrapped = str(body or "").strip()
    if not wrapped.startswith(BHADOO_WRAPPER_PREFIX) or not wrapped.endswith(BHADOO_WRAPPER_SUFFIX):
        if wrapped.startswith(BHADOO_WRAPPER_PREFIX):
            raise PermissionError(
                "The Bhadoo index rejected the listing. The folder may be password-protected "
                "or require browser authentication."
            )
        raise ValueError("The Bhadoo index did not return its expected directory-list response")

    encoded = wrapped[len(BHADOO_WRAPPER_PREFIX):-len(BHADOO_WRAPPER_SUFFIX)][::-1]
    try:
        decoded = b64decode(encoded, validate=True).decode("utf-8")
        result = json.loads(decoded)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Could not decode the Bhadoo directory listing response") from error

    if not isinstance(result, dict):
        raise ValueError("The Bhadoo directory listing response was not a JSON object")
    return result


def _bhadoo_url(base: str, path: str) -> str:
    """Build a Bhadoo drive path URL while preserving its numeric drive prefix."""

    parsed = urlsplit(base)
    encoded_path = quote(path, safe="/:")
    return urlunsplit((parsed.scheme, parsed.netloc, encoded_path, parsed.query, ""))


def _bhadoo_list_page(session: Session, page_url: str, page_index: int, page_token: str | None) -> tuple[list[dict[str, object]], str | None]:
    """Fetch one Bhadoo GDIndex listing page using the same POST protocol as its web UI."""

    parsed = urlsplit(page_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    headers = {
        **REQUEST_HEADERS,
        "Accept": "*/*",
        "Referer": page_url,
        "Origin": origin,
        "X-Requested-With": "XMLHttpRequest",
    }
    form_values = {
        "password": "",
        "page_token": page_token or "",
        "page_index": page_index,
    }
    response = session.post(
        page_url,
        json=form_values,
        headers=headers,
        timeout=(30, 60),
    )
    try:
        # Older Bhadoo workers use request.formData(); newer/custom workers use
        # request.json(). Prefer JSON, then retry form encoding only when the
        # response explicitly indicates an unsupported content type/form parser.
        if not response.ok:
            error_body = " ".join((response.text or "").split())[:1200]
            lowered_error = error_body.casefold()
            legacy_form_markers = (
                "formdata",
                "form data",
                "unsupported media type",
                "content-type",
            )
            if response.status_code in {400, 415, 500} and any(
                marker in lowered_error for marker in legacy_form_markers
            ):
                response.close()
                form_headers = {
                    **headers,
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                }
                response = session.post(
                    page_url,
                    data=urlencode(form_values),
                    headers=form_headers,
                    timeout=(30, 60),
                )

        if response.status_code in {401, 403}:
            raise PermissionError(
                "The Bhadoo directory rejected the listing request. It may require a password, "
                "Basic Authentication, or browser-only access."
            )
        if not response.ok:
            detail = " ".join((response.text or "").split())[:800]
            raise OSError(
                f"Bhadoo listing endpoint returned HTTP {response.status_code} "
                f"for {urlsplit(page_url).path!r}: {detail or response.reason or 'no response body'}"
            )
        payload = _decode_bhadoo_response(response.text)
    finally:
        response.close()

    error_data = payload.get("error")
    if isinstance(error_data, dict) and str(error_data.get("code") or "") == "401":
        raise PermissionError("This Bhadoo folder is password-protected; its folder password is required.")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise OSError("Bhadoo returned an empty directory listing")
    raw_files = data.get("files")
    if not isinstance(raw_files, list):
        raise OSError("Bhadoo returned a directory listing without a files array")

    files = [item for item in raw_files if isinstance(item, dict)]
    next_token = payload.get("nextPageToken") or data.get("nextPageToken")
    return files, str(next_token) if next_token else None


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
    return None


def _inspect_bhadoo_html_directory_sync(link: str) -> HttpDirectoryListing:
    """Render Bhadoo's real page in Chromium and extract its client-populated file rows."""

    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise RuntimeError(
            "Bhadoo directory links need the Playwright browser renderer. Install the project requirements "
            "and run 'python -m playwright install chromium'."
        ) from error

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

    with sync_playwright() as playwright:
        executable = _browser_executable()
        launch_options: dict[str, object] = {"headless": True, "args": browser_args}
        if executable:
            launch_options["executable_path"] = executable

        try:
            browser = playwright.chromium.launch(**launch_options)
        except Exception as error:
            if executable:
                raise RuntimeError(
                    f"Could not start the installed browser at {executable!r}. "
                    "Install Chromium or run 'python -m playwright install chromium'."
                ) from error
            raise RuntimeError(
                "No Chromium browser is installed for Playwright. Run 'python -m playwright install chromium' "
                "or install Chromium/Google Chrome on the server."
            ) from error

        try:
            context = browser.new_context(
                user_agent=REQUEST_HEADERS["User-Agent"],
                accept_downloads=False,
                ignore_https_errors=False,
                viewport={"width": 1440, "height": 1000},
            )
            page = context.new_page()
            page.set_default_timeout(45000)
            page.set_default_navigation_timeout(60000)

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
                pages_scanned += 1
                while True:
                    if pages_scanned >= MAX_DIRECTORY_PAGES:
                        raise OSError(f"Bhadoo folder contains more than {MAX_DIRECTORY_PAGES} rendered listing pages")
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

                    if not raw_download:
                        continue
                    download_url = _clean_http_url(urljoin(directory_url, raw_download))
                    if not _is_same_origin(requested, download_url):
                        continue
                    if "download.aspx" not in urlsplit(download_url).path.casefold():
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
                    "Chromium rendered the Bhadoo page, but its file list contained no downloadable rows. "
                    "The source may require authentication or use an unsupported listing layout."
                )

            ordered_entries = tuple(sorted(entries.values(), key=lambda entry: (entry.relative_parts, entry.url)))
            return HttpDirectoryListing(root_name=root_name, entries=ordered_entries)
        finally:
            browser.close()

def _inspect_bhadoo_directory_sync(link: str) -> HttpDirectoryListing:
    """Recursively enumerate a Bhadoo GDIndex folder using its native listing API."""

    requested = _clean_http_url(link)
    requested_parts = urlsplit(requested)
    root_path = unquote(requested_parts.path)
    if not re.match(r"^/\d+:/", root_path):
        raise ValueError("Not a Bhadoo GDIndex drive path")
    if not root_path.endswith("/"):
        raise ValueError("A Bhadoo folder URL must end with a slash")
    root_segments = root_path.split("/")
    if any(segment in {".", ".."} or "\\" in segment or "\x00" in segment for segment in root_segments):
        raise ValueError("The Bhadoo folder URL contains an unsafe path")

    root_component = root_path.rstrip("/").rsplit("/", 1)[-1]
    root_name = safe_torrent_component(root_component or (requested_parts.hostname or "Google Drive"))
    session = Session()
    session.headers.update(REQUEST_HEADERS)
    try:
        page = session.get(
            requested,
            allow_redirects=True,
            headers={"Referer": requested},
            timeout=(30, 60),
        )
        try:
            page.raise_for_status()
            resolved_root = _clean_http_url(page.url)
            if not _is_same_origin(requested, resolved_root):
                raise OSError("The Bhadoo folder redirected to another host; refusing to import it")
            resolved_path = unquote(urlsplit(resolved_root).path)
            drive_root = "/" + root_path.lstrip("/").split("/", 1)[0] + "/"
            if not resolved_path.startswith(drive_root):
                raise OSError("The Bhadoo folder redirected outside its drive root")
            if resolved_path.rstrip("/") != root_path.rstrip("/"):
                raise OSError("The Bhadoo folder redirected outside the submitted directory")
            root_page_url = _bhadoo_url(resolved_root, root_path)
        finally:
            page.close()

        pending_directories: list[tuple[str, tuple[str, ...]]] = [(root_page_url, ())]
        visited_directories: set[str] = set()
        entries: dict[tuple[str, ...], HttpDirectoryEntry] = {}
        pages_scanned = 0

        while pending_directories:
            directory_url, parent_parts = pending_directories.pop(0)
            normalized_url = urlunsplit((
                urlsplit(directory_url).scheme,
                urlsplit(directory_url).netloc,
                unquote(urlsplit(directory_url).path),
                urlsplit(directory_url).query,
                "",
            ))
            if normalized_url in visited_directories:
                continue
            visited_directories.add(normalized_url)

            page_token: str | None = None
            page_index = 0
            while True:
                if pages_scanned >= MAX_DIRECTORY_PAGES:
                    raise OSError(f"Bhadoo folder contains more than {MAX_DIRECTORY_PAGES} listing pages")
                files, next_token = _bhadoo_list_page(session, directory_url, page_index, page_token)
                pages_scanned += 1

                for item in files:
                    raw_name = str(item.get("name") or "")
                    if not raw_name.strip() or raw_name in {".", ".."} or "/" in raw_name or "\\" in raw_name:
                        continue
                    name = safe_torrent_component(raw_name)
                    relative_parts = (*parent_parts, name)
                    mime_type = str(item.get("mimeType") or "")

                    if mime_type == BHADOO_FOLDER_MIME:
                        child_path = unquote(urlsplit(directory_url).path).rstrip("/") + "/" + raw_name + "/"
                        child_url = _bhadoo_url(directory_url, child_path)
                        pending_directories.append((child_url, relative_parts))
                        continue

                    try:
                        size = max(0, int(item.get("size") or 0))
                    except (TypeError, ValueError):
                        size = 0
                    file_path = unquote(urlsplit(directory_url).path).rstrip("/") + "/" + raw_name
                    file_url = _bhadoo_url(directory_url, file_path)
                    entries.setdefault(
                        relative_parts,
                        HttpDirectoryEntry(file_url, relative_parts, size, mime_type or None, directory_url),
                    )
                    if len(entries) > MAX_DIRECTORY_FILES:
                        raise OSError(f"Bhadoo folder contains more than {MAX_DIRECTORY_FILES} files")

                if not next_token:
                    break
                page_token = next_token
                page_index += 1

        if not entries:
            raise ValueError("The Bhadoo folder listing was readable, but it contained no downloadable files")

        ordered_entries = tuple(sorted(entries.values(), key=lambda entry: (entry.relative_parts, entry.url)))
        return HttpDirectoryListing(root_name=root_name, entries=ordered_entries)
    finally:
        session.close()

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


async def download_http_directory(
        file: File,
        listing: HttpDirectoryListing,
        selected_files: set[int] | None = None,
) -> AsyncGenerator[Progress]:
    """Download every indexed file and store it beneath a new directory in StoreLimitless."""

    data_center = DataCenter(file.data_center)
    if data_center is None:
        raise ValueError(f"Unsupported data center: {file.data_center}")

    base_directory = await Directory.get(file.username, did=file.directory_id)
    if base_directory is None or base_directory.id is None:
        raise ValueError("The destination directory no longer exists")

    try:
        max_downloads = max(1, min(16, int(os.environ.get("STORELIMITLESS_HTTP_DIRECTORY_DOWNLOADS", "4"))))
    except ValueError:
        max_downloads = 4

    progress = Progress(listing.root_name, "Creating directories", 0)
    progress.ingestion_type = "http_directory"
    progress.download_active = True

    root_directory = await ensure_torrent_directory(file.username, base_directory, (listing.root_name,))
    directory_cache: dict[tuple[str, ...], Directory] = {(): root_directory}
    items: list[JsonObject] = []
    work_queue: Queue[tuple[int, HttpDirectoryEntry, Directory, JsonObject] | None] = Queue()
    workers: list[Task[None]] = []

    selected_entries = [
        (index, entry)
        for index, entry in enumerate(listing.entries)
        if selected_files is None or index in selected_files
    ]
    if selected_files is not None and (not selected_files or len(selected_entries) != len(selected_files)):
        raise ValueError("The selected HTTP directory file indexes are invalid or no longer available")

    for index, entry in selected_entries:
        parent_parts = entry.relative_parts[:-1]
        target_directory = directory_cache.get(parent_parts)
        if target_directory is None:
            target_directory = await ensure_torrent_directory(
                file.username,
                base_directory,
                (listing.root_name, *parent_parts),
            )
            directory_cache[parent_parts] = target_directory

        relative_path = "/".join((listing.root_name, *entry.relative_parts))
        item: JsonObject = {
            "file_index": index,
            "torrent_index": 0,
            "name": relative_path,
            "path": relative_path,
            "size": entry.size,
            "total": entry.size,
            "transfer": 0,
            "download_transfer": 0,
            "download_total": entry.size,
            "download_speed": 0.0,
            "download_eta": None,
            "upload_transfer": 0,
            "upload_total": 0,
            "upload_speed": 0.0,
            "upload_eta": None,
            "status": "queued",
            "message": "Queued for download",
        }
        items.append(item)
        work_queue.put_nowait((index, entry, target_directory, item))

    for _ in range(min(max_downloads, len(items))):
        work_queue.put_nowait(None)

    def refresh_snapshot(message: str | None = None) -> None:
        """Publish aggregate download/storage progress and per-file details."""

        download_transfer = 0
        download_total = 0
        upload_transfer = 0
        upload_total = 0
        download_speed = 0.0
        upload_speed = 0.0

        sample_at = monotonic()
        for item in items:
            size = max(0, int(item.get("size") or item.get("total") or 0))
            status = str(item.get("status") or "queued")
            item_download = max(0, int(item.get("download_transfer") or 0))
            item_download_total = max(0, int(item.get("download_total") or 0))
            item_upload = max(0, int(item.get("upload_transfer") or 0))
            item_upload_total = max(0, int(item.get("upload_total") or 0))

            if status == "completed":
                item_download = max(item_download, size)
                item_upload = max(item_upload, size)
                item_download_total = max(item_download_total, size)
                item_upload_total = max(item_upload_total, size)

            item["download_transfer"] = item_download
            item["upload_transfer"] = item_upload

            for phase, counter, phase_total in (
                ("download", item_download, item_download_total),
                ("upload", item_upload, item_upload_total),
            ):
                previous_at = float(item.get(f"_{phase}_sample_at") or sample_at)
                elapsed = max(0.0, sample_at - previous_at)
                previous_bytes = max(0, int(item.get(f"_{phase}_sample_bytes") or 0))
                previous_speed = max(0.0, float(item.get(f"{phase}_speed") or 0))
                last_moved_at = float(item.get(f"_{phase}_last_moved_at") or sample_at)

                if counter < previous_bytes:
                    speed = 0.0
                    last_moved_at = sample_at
                elif elapsed > 0 and counter > previous_bytes:
                    measured_speed = (counter - previous_bytes) / elapsed
                    speed = measured_speed if previous_speed <= 0 else previous_speed * 0.7 + measured_speed * 0.3
                    last_moved_at = sample_at
                else:
                    speed = 0.0 if sample_at - last_moved_at >= 4 else previous_speed

                item[f"{phase}_speed"] = speed
                item[f"{phase}_eta"] = (
                    max(0.0, (phase_total - counter) / speed)
                    if phase_total > counter and speed > 0 else None
                )
                item[f"_{phase}_sample_at"] = sample_at
                item[f"_{phase}_sample_bytes"] = counter
                item[f"_{phase}_last_moved_at"] = last_moved_at

            download_transfer += item_download
            download_total += item_download_total
            upload_transfer += item_upload
            upload_total += item_upload_total
            download_speed += max(0.0, float(item.get("download_speed") or 0))
            upload_speed += max(0.0, float(item.get("upload_speed") or 0))

        progress.name = listing.root_name
        progress.ingestion_type = "http_directory"
        progress.download_active = any(item.get("status") in {"queued", "downloading"} for item in items)
        progress.download_transfer = download_transfer
        progress.download_total = download_total
        progress.transfer = upload_transfer
        progress.total = upload_total
        progress.download_speed = download_speed
        progress.upload_speed = upload_speed
        progress.torrent_items = [
            {key: value for key, value in item.items() if not key.startswith("_")}
            for item in items
        ]
        progress.file_counts = {
            "discovered": len(items),
            "pending": sum(item.get("status") == "queued" for item in items),
            "downloading": sum(item.get("status") == "downloading" for item in items),
            "downloaded": sum(item.get("status") in {"uploading", "completed"} for item in items),
            "waiting_upload": 0,
            "uploading": sum(item.get("status") == "uploading" for item in items),
            "completed": sum(item.get("status") == "completed" for item in items),
            "failed": sum(item.get("status") == "error" for item in items),
            "cancelled": sum(item.get("status") in {"cancelled", "skipped"} for item in items),
        }
        if message:
            progress.message = message

    async def download_worker() -> None:
        """Run independent HTTP downloads while the shared upload manager controls storage writes."""

        from core.utils.download_ import download_unprocessed_link

        while True:
            work = await work_queue.get()
            if work is None:
                work_queue.task_done()
                return

            index, entry, target_directory, item = work
            relative_parts = entry.relative_parts
            target_path = "/".join((listing.root_name, *relative_parts))
            local_file_name = relative_parts[-1]
            remote_file = File(
                directory_id=int(target_directory.id),
                name=local_file_name,
                type=entry.mime_type or get_file_mime_type(local_file_name) or "application/octet-stream",
                size=entry.size,
                modified_at=datetime.now(timezone.utc),
                links=[],
                data_center=file.data_center,
                username=file.username,
            )

            item["status"] = "downloading"
            item["message"] = "Downloading file"
            try:
                async with aclosing(download_unprocessed_link(remote_file, entry.url, referer=entry.referer)) as download_stream:
                    async for child_progress in download_stream:
                        declared_download_size = max(0, int(child_progress.download_total or 0))
                        download_size = max(
                            entry.size,
                            declared_download_size,
                            int(child_progress.total or child_progress.transfer or 0),
                        )
                        downloaded = max(0, int(child_progress.download_transfer or 0))
                        uploaded = max(0, int(child_progress.transfer or 0))
                        stored_size = max(0, int(child_progress.total or download_size))
                        item.update({
                            "name": target_path,
                            "path": target_path,
                            "size": max(int(item.get("size") or 0), download_size, stored_size),
                            "total": max(download_size, stored_size),
                            "transfer": uploaded,
                            "download_transfer": downloaded,
                            "download_total": download_size,
                            "upload_transfer": uploaded,
                            "upload_total": max(stored_size, download_size),
                            # Unknown-length downloads remain in the download stage until
                            # the producer completes and publishes its final byte count.
                            "status": "uploading" if download_size > 0 and downloaded >= download_size else "downloading",
                            "message": str(child_progress.message or "Downloading file")[:300],
                        })
                        await sleep(0)

                await remote_file.save()
                final_path = "/".join((listing.root_name, *relative_parts[:-1], remote_file.name))
                final_size = max(0, int(remote_file.size or 0))
                item.update({
                    "name": final_path,
                    "path": final_path,
                    "size": final_size,
                    "total": final_size,
                    "transfer": final_size,
                    "download_transfer": final_size,
                    "download_total": final_size,
                    "upload_transfer": final_size,
                    "upload_total": final_size,
                    "download_speed": 0.0,
                    "download_eta": None,
                    "upload_speed": 0.0,
                    "upload_eta": None,
                    "status": "completed",
                    "message": "Completed",
                })
                write_log(
                    "INFO", data_center, "HTTP DIRECTORY", file.username,
                    f"Imported HTTP directory file index={index} path={final_path!r} size={final_size}",
                )
            except Exception as error:
                item.update({
                    "status": "error",
                    "message": f"Download/upload failed: {sanitize_sensitive_urls(str(error))[:180]}",
                })
                write_log(
                    "ERROR", data_center, "HTTP DIRECTORY", file.username,
                    f"Failed to import HTTP directory entry {target_path!r}: {sanitize_sensitive_urls(str(error))}",
                )
            finally:
                work_queue.task_done()

    try:
        workers = [
            create_task(download_worker(), name=f"http-directory-download-{index}")
            for index in range(min(max_downloads, len(items)))
        ]

        while any(not worker.done() for worker in workers):
            if any(item.get("status") == "downloading" for item in items):
                stage = "Downloading files"
            elif any(item.get("status") == "uploading" for item in items):
                stage = "Uploading files"
            else:
                stage = "Waiting for downloads"
            refresh_snapshot(stage)
            yield progress
            await sleep(0.25)

        await gather(*workers)
        failures = sum(item.get("status") == "error" for item in items)
        progress.download_active = False
        refresh_snapshot(
            f"Upload failed: {failures} of {len(items)} HTTP directory files failed"
            if failures else "HTTP directory import complete"
        )
        yield progress
        write_log(
            "INFO" if not failures else "WARNING",
            data_center,
            "HTTP DIRECTORY",
            file.username,
            f"HTTP directory import finished for {listing.root_name!r}: "
            f"{len(items) - failures} succeeded, {failures} failed",
        )
    finally:
        for worker in workers:
            if not worker.done():
                worker.cancel()
        await gather(*workers, return_exceptions=True)
