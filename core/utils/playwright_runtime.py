"""Provision Playwright's Chromium browser automatically for desktop server builds."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from threading import Lock


_INSTALL_LOCK = Lock()
_READY_EXECUTABLE: Path | None = None


def _is_android_runtime() -> bool:
    """Detect the standalone Chaquopy runtime, which does not support desktop Playwright."""
    return os.environ.get("STORELIMITLESS_ANDROID_RUNTIME") == "1" or "ANDROID_ARGUMENT" in os.environ


def _browser_cache_directory() -> Path:
    """Return a writable, persistent per-user directory for Playwright browser binaries."""
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return root / "StoreLimitless" / "ms-playwright"

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "StoreLimitless" / "ms-playwright"

    cache_home = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return cache_home / "StoreLimitless" / "ms-playwright"


def _playwright_executable() -> Path:
    """Read the Chromium executable path expected by the installed Playwright package."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        return Path(playwright.chromium.executable_path)


def _launch_check(executable: Path) -> None:
    """Launch and close Chromium once so missing binaries or OS libraries are detected early."""
    from playwright.sync_api import sync_playwright

    browser_args = ["--disable-dev-shm-usage"]
    if sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0:
        browser_args.append("--no-sandbox")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=browser_args)
        try:
            actual_executable = Path(playwright.chromium.executable_path)
            if not actual_executable.is_file():
                raise FileNotFoundError(f"Playwright Chromium executable is missing: {actual_executable}")
            if executable != actual_executable:
                raise RuntimeError(
                    f"Playwright resolved Chromium to {actual_executable}, not the expected path {executable}."
                )
        finally:
            browser.close()


def _install_chromium(browser_cache: Path) -> None:
    """Run the Playwright-bundled Node CLI; this also works inside PyInstaller executables."""
    try:
        from playwright._impl._driver import compute_driver_executable, get_driver_env
    except ImportError as error:
        raise RuntimeError(
            "The Playwright Python package is not included in this StoreLimitless build. "
            "Rebuild the desktop server with the current requirements and PyInstaller spec."
        ) from error

    node_executable, cli_path = compute_driver_executable()
    environment = get_driver_env()
    environment["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_cache)

    command = [node_executable, cli_path, "install", "chromium"]
    try:
        result = subprocess.run(
            command,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1200,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        output = error.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        raise RuntimeError(
            "Automatic Chromium installation timed out after 20 minutes. "
            "Check the network connection and available disk space, then restart StoreLimitless."
        ) from error
    except OSError as error:
        raise RuntimeError(f"Could not start Playwright's bundled browser installer: {error}") from error

    if result.returncode != 0:
        details = (result.stdout or "").strip()[-4000:]
        raise RuntimeError(
            "Playwright could not download Chromium automatically. "
            "Check the network connection and available disk space."
            + (f" Installer output: {details}" if details else "")
        )


def ensure_playwright_chromium() -> Path:
    """
    Ensure the Playwright version bundled with this server has a working Chromium.

    Linux and Windows executables download the browser on first startup into a
    persistent user cache. Subsequent starts reuse it. The browser is launched
    briefly as a health check; actual browser sessions are created for imports.
    """
    global _READY_EXECUTABLE

    if _is_android_runtime():
        raise RuntimeError(
            "Playwright-managed Chromium is not supported by the Android runtime. "
            "The Android APK uses its native WebView and does not contain a desktop Chromium binary."
        )

    with _INSTALL_LOCK:
        if _READY_EXECUTABLE is not None and _READY_EXECUTABLE.is_file():
            return _READY_EXECUTABLE

        browser_cache = _browser_cache_directory()
        browser_cache.mkdir(parents=True, exist_ok=True)

        # Set this before importing/starting Playwright. Playwright normally uses
        # a bundle-local path in frozen apps, which is temporary or read-only.
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_cache)

        try:
            executable = _playwright_executable()
        except ImportError as error:
            raise RuntimeError(
                "Playwright is not available in this server environment. "
                "The desktop executable should include it automatically; rebuild the server if it does not."
            ) from error

        if not executable.is_file():
            print(
                "Playwright Chromium is missing. Downloading the managed browser into "
                f"{browser_cache} (first launch only)...",
                flush=True,
            )
            _install_chromium(browser_cache)
            executable = _playwright_executable()

        if not executable.is_file():
            raise RuntimeError(
                f"Chromium installation finished, but the expected browser is still missing: {executable}"
            )

        try:
            _launch_check(executable)
        except Exception as error:
            raise RuntimeError(
                "Chromium was downloaded, but StoreLimitless could not start it. "
                "On Linux, the host may be missing Chromium system libraries. "
                f"Browser path: {executable}. Details: {error}"
            ) from error

        _READY_EXECUTABLE = executable
        return executable
