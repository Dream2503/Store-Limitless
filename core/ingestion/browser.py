"""Provision Playwright's Chromium browser and Linux runtime dependencies."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from shutil import which
from threading import Event, Lock
from time import monotonic

from core.utils.process_env import host_process_env

_INSTALL_LOCK = Lock()
_STOP_SETUP = Event()
_READY_EXECUTABLE: Path | None = None


class ChromiumSetupCancelled(RuntimeError):
    """The server is shutting down; do not start or retry browser provisioning."""


def cancel_playwright_setup() -> None:
    _STOP_SETUP.set()


def _check_setup_running() -> None:
    if _STOP_SETUP.is_set():
        raise ChromiumSetupCancelled("Chromium setup cancelled during server shutdown.")


def _stop_setup_process(process: subprocess.Popen) -> None:
    """Stop the installer and its children without waiting for a download."""
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=2, check=False)
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        process.terminate()
    except OSError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        try:
            if os.name != "nt":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass


def _run_setup_command(command: list[str], *, timeout: float, env=None) -> subprocess.CompletedProcess:
    """Capture installer output while periodically checking for server shutdown."""
    _check_setup_running()
    options = {"start_new_session": True} if os.name != "nt" else {}
    process = subprocess.Popen(command, env=host_process_env(env), stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace", **options)
    deadline = monotonic() + timeout
    try:
        while True:
            _check_setup_running()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                output, _ = process.communicate(timeout=min(0.25, remaining))
                return subprocess.CompletedProcess(command, process.returncode, output)
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            _stop_setup_process(process)
        if process.stdout is not None:
            process.stdout.close()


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


def _linux_browser_runtime_targets(executable: Path, browser_cache: Path) -> list[Path]:
    """Return the full Chromium binary and the headless shell used by Playwright."""
    targets = [executable]

    # Since Playwright split the headless shell into its own browser package,
    # chromium.executable_path alone is not enough to inspect runtime libraries.
    # Both packages use the same revision suffix (chromium-XXXX and
    # chromium_headless_shell-XXXX).
    revision = executable.parent.parent.name.removeprefix("chromium-")
    if revision != executable.parent.parent.name:
        targets.extend((
            browser_cache / f"chromium_headless_shell-{revision}" / "chrome-linux" / "headless_shell",
            browser_cache / f"chromium_headless_shell-{revision}" / "chrome-headless-shell-linux64" / "chrome-headless-shell",
            executable.parent.parent / "chrome-headless-shell-linux64" / "chrome-headless-shell",
        ))

    # Retain compatibility with revisions whose browser package used a different
    # subdirectory layout. Only check candidates inside the managed cache.
    for pattern in (
        "chromium_headless_shell-*/chrome-linux/headless_shell",
        "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell",
        "chromium-*/chrome-headless-shell-linux64/chrome-headless-shell",
    ):
        targets.extend(browser_cache.glob(pattern))

    unique: list[Path] = []
    seen: set[str] = set()
    for target in targets:
        key = str(target)
        if key not in seen and target.is_file():
            seen.add(key)
            unique.append(target)
    return unique


def _linux_missing_shared_libraries(executable: Path, browser_cache: Path) -> list[str]:
    """Return missing shared libraries for every Chromium binary Playwright may launch."""
    if not sys.platform.startswith("linux"):
        return []

    ldd = which("ldd")
    if ldd is None:
        return []

    missing: set[str] = set()
    for target in _linux_browser_runtime_targets(executable, browser_cache):
        try:
            result = _run_setup_command([ldd, str(target)], timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            continue

        for line in (result.stdout or "").splitlines():
            if "=> not found" in line:
                missing.add(line.split("=>", maxsplit=1)[0].strip())

    return sorted(missing)


def _install_linux_chromium_dependencies(browser_cache: Path) -> None:
    """Install Playwright's OS packages on the machine that will run Chromium."""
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
    installer = [node_executable, cli_path, "install-deps", "chromium"]

    # System packages need administrator rights. Use the desktop authorization
    # prompt where available, otherwise use sudo. A non-interactive service must
    # never hang waiting for a password it cannot receive.
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        command = installer
    elif which("pkexec") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        command = [which("pkexec") or "pkexec", *installer]
    elif which("sudo"):
        sudo = which("sudo") or "sudo"
        # The server prompt owns stdin; a background installer must never
        # compete for keyboard input or wait for a terminal password.
        command = [sudo, "-n", *installer]
    else:
        raise RuntimeError(
            "Chromium is missing Linux system libraries, but StoreLimitless cannot obtain administrator "
            "permissions to install them. Run StoreLimitless once with administrator privileges, or install "
            "the Playwright Chromium dependencies with your Linux distribution's package manager."
        )

    print(
        "Installing/verifying Playwright's Chromium Linux system dependencies on this machine...",
        flush=True,
    )
    try:
        result = _run_setup_command(command, env=environment, timeout=900)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            "Installing Chromium's Linux system dependencies timed out after 15 minutes. "
            "Check the package-manager/network connection and restart StoreLimitless."
        ) from error
    except OSError as error:
        raise RuntimeError(f"Could not start the Linux Chromium dependency installer: {error}") from error

    if result.returncode != 0:
        details = (result.stdout or "").strip()[-5000:]
        raise RuntimeError(
            "Playwright could not install Chromium's Linux system dependencies. "
            "Run StoreLimitless with administrator privileges or install the dependencies manually."
            + (f" Installer output: {details}" if details else "")
        )


def _ensure_linux_chromium_dependencies(executable: Path, browser_cache: Path) -> None:
    """Install missing Linux libraries for both Chromium and its headless shell."""
    missing = _linux_missing_shared_libraries(executable, browser_cache)
    if not missing:
        return

    print(f"Missing Chromium runtime libraries: {', '.join(missing)}", flush=True)
    _install_linux_chromium_dependencies(browser_cache)

    remaining = _linux_missing_shared_libraries(executable, browser_cache)
    if remaining:
        raise RuntimeError(
            "Chromium still has unresolved Linux shared libraries after dependency installation: "
            + ", ".join(remaining)
        )


def _launch_check(executable: Path) -> None:
    """Launch and close Chromium once so missing binaries or OS libraries are detected early."""
    from playwright.sync_api import sync_playwright

    browser_args = ["--disable-dev-shm-usage"]
    if sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0:
        browser_args.append("--no-sandbox")

    _check_setup_running()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=browser_args, timeout=15000,
                                             env=host_process_env())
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
        result = _run_setup_command(command, env=environment, timeout=1200)
    except subprocess.TimeoutExpired as error:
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
    persistent user cache. On Linux, missing shared libraries are detected and
    Playwright's OS dependencies are installed on the target machine when
    administrator authorization is available. Subsequent starts reuse the
    ready browser. The browser is launched briefly as a health check.
    """
    global _READY_EXECUTABLE

    if _is_android_runtime():
        raise RuntimeError(
            "Playwright-managed Chromium is not supported by the Android runtime. "
            "The Android APK uses its native WebView and does not contain a desktop Chromium binary."
        )

    _check_setup_running()
    with _INSTALL_LOCK:
        _check_setup_running()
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

        if sys.platform.startswith("linux"):
            _ensure_linux_chromium_dependencies(executable, browser_cache)

        try:
            _launch_check(executable)
        except ChromiumSetupCancelled:
            raise
        except Exception as first_error:
            _check_setup_running()
            if not sys.platform.startswith("linux"):
                raise RuntimeError(
                    "Chromium was downloaded, but StoreLimitless could not start it. "
                    f"Browser path: {executable}. Details: {first_error}"
                ) from first_error

            # ldd cannot report every runtime problem (for example a library
            # loaded dynamically by headless_shell). On Linux, repair the complete
            # Playwright dependency set once after a failed launch, then retry the
            # actual browser process. This is important on hosted runtimes such as
            # Colab, where the build machine's packages are not present at runtime.
            try:
                print(
                    "Chromium was downloaded but its first headless launch failed. "
                    "Verifying the full/headless browser downloads, repairing host dependencies, and retrying...",
                    flush=True,
                )
                # Re-run the idempotent browser installer so a partially
                # downloaded headless-shell package is repaired as well as OS
                # libraries. This is normally a fast no-op when both binaries
                # were downloaded successfully.
                _install_chromium(browser_cache)
                executable = _playwright_executable()
                if not executable.is_file():
                    raise FileNotFoundError(
                        f"Playwright Chromium executable is still missing after repair: {executable}"
                    )
                _install_linux_chromium_dependencies(browser_cache)
                remaining = _linux_missing_shared_libraries(executable, browser_cache)
                if remaining:
                    raise RuntimeError(
                        "Chromium still has unresolved Linux shared libraries: " + ", ".join(remaining)
                    )
                _launch_check(executable)
            except ChromiumSetupCancelled:
                raise
            except Exception as repair_error:
                raise RuntimeError(
                    "Chromium was downloaded, but StoreLimitless could not start it even after "
                    "repairing the browser download and the host's Playwright dependencies. "
                    f"Browser path: {executable}. "
                    f"First launch error: {first_error}. "
                    f"Browser/dependency repair retry error: {repair_error}"
                ) from repair_error

        _check_setup_running()
        _READY_EXECUTABLE = executable
        return executable
