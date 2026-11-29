#!/usr/bin/env bash
# This file is checked out with LF endings; see the repository .gitattributes.

set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${VERSION:-0.1.0}"

mkdir -p "$ROOT/build/logs"
exec > >(tee "$ROOT/build/logs/build-desktop.log") 2>&1

die() {
    echo "ERROR: $*" >&2
    exit 1
}

usage() {
    cat <<USAGE
Internal usage: $0 [<linux_server:0|1> <windows_server:0|1>]

Without arguments, builds only the Linux CLOUD executable (legacy behavior).

When arguments are provided, each selected OS builds both HOST variants: LOCAL and CLOUD.

Examples:
  $0          # Linux CLOUD executable only
  $0 1 0      # 2 Linux executables (LOCAL + CLOUD)
  $0 0 1      # 2 Windows executables (LOCAL + CLOUD)
  $0 1 1      # all 4 executables
USAGE
}

DEFAULT_CLOUD_ONLY=0

if [[ $# -eq 0 ]]; then
    BUILD_LINUX=1
    BUILD_WINDOWS=0
    DEFAULT_CLOUD_ONLY=1
elif [[ $# -eq 2 ]]; then
    for arg in "$@"; do
        [[ "$arg" == "0" || "$arg" == "1" ]] || { usage; exit 1; }
    done

    BUILD_LINUX="$1"
    BUILD_WINDOWS="$2"
else
    usage
    exit 1
fi

if [[ "$BUILD_LINUX" != "1" && "$BUILD_WINDOWS" != "1" ]]; then
    die "Nothing to build. Select Linux, Windows, or both."
fi

[[ "$VERSION" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]] \
    || die "Invalid VERSION '$VERSION'. Use only letters, digits, dots, underscores, plus, and hyphens."

SPEC="$ROOT/storelimitless-backend.spec"
REQUIREMENTS="$ROOT/requirements.txt"
BUILD_SCRIPT="$ROOT/scripts/internal/build-desktop.sh"
CONFIG="$ROOT/core/config.py"
FRONTEND="$ROOT/frontend"
FRONTEND_DIST="$FRONTEND/dist"
SDK_BIN_ROOT="$ROOT/Store-Limitless-api/src/storelimitless/bin"
RELEASE_ROOT="$ROOT/build/releases"
LINUX_RELEASE_DIR="$RELEASE_ROOT/linux"
WINDOWS_RELEASE_DIR="$RELEASE_ROOT/windows"

# Install native build prerequisites on common Linux distributions.
# Node is managed separately below so Vite always gets a supported version.
run_privileged() {
    if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
        "$@"
    elif command -v sudo >/dev/null 2>&1; then
        sudo "$@"
    else
        die "Installing build prerequisites needs root access. Install sudo or rerun this script as root."
    fi
}

package_installed() {
    local manager="$1"
    local package="$2"

    case "$manager" in
        apt) dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q 'install ok installed' ;;
        dnf|zypper) rpm -q "$package" >/dev/null 2>&1 ;;
        pacman) pacman -Q "$package" >/dev/null 2>&1 ;;
        apk) apk info -e "$package" >/dev/null 2>&1 ;;
        *) return 1 ;;
    esac
}

install_missing_packages() {
    local manager="$1"
    shift
    local -a packages=("$@")
    local -a missing=()
    local package

    for package in "${packages[@]}"; do
        if ! package_installed "$manager" "$package"; then
            missing+=("$package")
        fi
    done

    if [[ "${#missing[@]}" -eq 0 ]]; then
        echo "==> Native build packages already installed"
        return
    fi

    local package_lock_fd=""
    if command -v flock >/dev/null 2>&1; then
        mkdir -p "$ROOT/build"
        exec {package_lock_fd}>"$ROOT/build/system-package-install.lock"
        flock -x "$package_lock_fd"
        # Another build stage may have installed these while this worker waited.
        missing=()
        for package in "${packages[@]}"; do
            package_installed "$manager" "$package" || missing+=("$package")
        done
        if [[ "${#missing[@]}" -eq 0 ]]; then
            echo "==> Native build packages were installed by another parallel build stage"
            exec {package_lock_fd}>&-
            return
        fi
    fi

    echo "==> Installing native build packages: ${missing[*]}"
    case "$manager" in
        apt)
            run_privileged apt-get update
            run_privileged apt-get install -y "${missing[@]}"
            ;;
        dnf)
            run_privileged dnf install -y "${missing[@]}"
            ;;
        pacman)
            run_privileged pacman -Sy --needed --noconfirm "${missing[@]}"
            ;;
        zypper)
            run_privileged zypper --non-interactive refresh
            run_privileged zypper --non-interactive install --no-recommends "${missing[@]}"
            ;;
        apk)
            run_privileged apk add --no-cache "${missing[@]}"
            ;;
    esac

    if [[ -n "$package_lock_fd" ]]; then
        exec {package_lock_fd}>&-
    fi
}

install_system_prerequisites() {
    local manager
    local -a packages=()

    if command -v apt-get >/dev/null 2>&1; then
        manager="apt"
        packages=(python3 python3-venv python3-dev build-essential file curl wget ca-certificates libffi-dev libssl-dev pkg-config xz-utils coreutils)
        if [[ "$BUILD_WINDOWS" == "1" ]]; then
            packages+=(wine wine64 winbind)
        fi
    elif command -v dnf >/dev/null 2>&1; then
        manager="dnf"
        packages=(python3 python3-devel gcc gcc-c++ make file curl wget ca-certificates libffi-devel openssl-devel pkgconf-pkg-config xz coreutils)
        if [[ "$BUILD_WINDOWS" == "1" ]]; then
            packages+=(wine winbind)
        fi
    elif command -v pacman >/dev/null 2>&1; then
        manager="pacman"
        packages=(python python-pip base-devel file curl wget ca-certificates openssl libffi pkgconf xz coreutils)
        if [[ "$BUILD_WINDOWS" == "1" ]]; then
            packages+=(wine winetricks)
        fi
    elif command -v zypper >/dev/null 2>&1; then
        manager="zypper"
        packages=(python3 python3-devel gcc gcc-c++ make file curl wget ca-certificates libffi-devel libopenssl-devel pkg-config xz coreutils)
        if [[ "$BUILD_WINDOWS" == "1" ]]; then
            packages+=(wine wine-32bit winbind)
        fi
    elif command -v apk >/dev/null 2>&1; then
        manager="apk"
        packages=(python3 py3-pip py3-virtualenv python3-dev build-base file curl wget ca-certificates libffi-dev openssl-dev pkgconf xz coreutils)
        if [[ "$BUILD_WINDOWS" == "1" ]]; then
            packages+=(wine)
        fi
    else
        # On uncommon distributions, allow users who already have every tool
        # to build without forcing an unsupported package-manager operation.
        for tool in python3 file curl wget tar xz sha256sum; do
            command -v "$tool" >/dev/null 2>&1 || die "No supported package manager was found and '$tool' is missing."
        done
        if [[ "$BUILD_WINDOWS" == "1" ]]; then
            for tool in wine wineboot winepath; do
                command -v "$tool" >/dev/null 2>&1 || die "Windows builds require '$tool'. Install Wine manually."
            done
        fi
        echo "==> No supported package manager detected; existing build tools will be used"
        return
    fi

    install_missing_packages "$manager" "${packages[@]}"

    for tool in python3 file curl wget tar xz sha256sum; do
        command -v "$tool" >/dev/null 2>&1 || die "'$tool' is still unavailable after prerequisite installation."
    done

    python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("Python 3.10 or newer is required to build StoreLimitless.")
PY

    if [[ "$BUILD_WINDOWS" == "1" ]]; then
        for tool in wine wineboot winepath; do
            command -v "$tool" >/dev/null 2>&1 || die "Windows builds require '$tool'. It was not found after installing Wine packages."
        done
    fi
}

node_supports_vite() {
    command -v node >/dev/null 2>&1 || return 1
    command -v npm >/dev/null 2>&1 || return 1

    node --version | python3 -c '
import sys
parts = sys.stdin.read().strip().lstrip("v").split(".")
try:
    major, minor = int(parts[0]), int(parts[1])
except (ValueError, IndexError):
    raise SystemExit(1)
supported = (major == 20 and minor >= 19) or (major == 22 and minor >= 12) or major > 22
raise SystemExit(0 if supported else 1)
'
}

ensure_node_runtime() {
    if node_supports_vite; then
        echo "==> Node $(node --version) and npm $(npm --version) are ready"
        return
    fi

    echo "==> Installing a supported Node.js LTS runtime locally for this build"
    local node_version="${NODE_RUNTIME_VERSION:-}"
    local node_arch
    local archive_name
    local archive_path
    local expected_sha
    local node_dir="$ROOT/build/node-runtime"

    # Reuse an already unpacked Node runtime before checking the network for
    # a newer release. The runtime is only replaced when it is unavailable or
    # no longer meets Vite's supported Node.js version requirements.
    if [[ -z "$node_version" && -x "$node_dir/bin/node" && -x "$node_dir/bin/npm" ]]; then
        local previous_path="$PATH"
        export PATH="$node_dir/bin:$PATH"
        if node_supports_vite; then
            echo "==> Reusing cached Node $(node --version) and npm $(npm --version)"
            return
        fi
        export PATH="$previous_path"
    fi

    if [[ -z "$node_version" ]]; then
        node_version="$(curl -fsSL --retry 3 https://nodejs.org/dist/index.json | python3 -c '
import json, sys
for release in json.load(sys.stdin):
    version = release.get("version", "")
    major = int(version.lstrip("v").split(".")[0]) if version else 0
    if release.get("lts") and major >= 22:
        print(version)
        break
')"
    fi
    [[ -n "$node_version" ]] || die "Could not determine a supported Node.js LTS release. Set NODE_RUNTIME_VERSION explicitly."

    [[ "$node_version" == v* ]] || node_version="v$node_version"
    [[ "$node_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Invalid NODE_RUNTIME_VERSION '$node_version'."

    case "$(uname -m)" in
        x86_64|amd64) node_arch="x64" ;;
        aarch64|arm64) node_arch="arm64" ;;
        *) die "Automatic Node.js installation does not support architecture $(uname -m)." ;;
    esac

    archive_name="node-${node_version}-linux-${node_arch}.tar.xz"
    archive_path="$ROOT/build/$archive_name"
    if [[ ! -s "$archive_path" ]]; then
        curl -fsSL --retry 3 "https://nodejs.org/dist/${node_version}/${archive_name}" -o "$archive_path" \
            || die "Could not download Node.js ${node_version}."
    else
        echo "==> Reusing cached Node.js archive: $archive_path"
    fi
    expected_sha="$(curl -fsSL --retry 3 "https://nodejs.org/dist/${node_version}/SHASUMS256.txt" | awk -v filename="$archive_name" '$2 == filename {print $1; exit}')"
    [[ "$expected_sha" =~ ^[a-fA-F0-9]{64}$ ]] || die "Could not find the official SHA-256 checksum for ${archive_name}."
    printf '%s  %s\n' "$expected_sha" "$archive_path" | sha256sum -c - \
        || die "Node.js archive checksum validation failed."

    # Extract over the existing cached runtime without deleting its directory.
    mkdir -p "$node_dir"
    tar -xJf "$archive_path" -C "$node_dir" --strip-components=1
    export PATH="$node_dir/bin:$PATH"

    node_supports_vite || die "Downloaded Node.js is not compatible with the installed frontend toolchain."
    echo "==> Node $(node --version) and npm $(npm --version) are ready"
}

install_playwright_linux_dependencies() {
    local python_executable="$1"
    local -a installer=("$python_executable" -m playwright install-deps chromium)

    echo "==> Preparing Playwright Chromium system dependencies"

    if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
        "${installer[@]}"
        return
    fi

    # Playwright's install-deps command installs OS packages and therefore
    # needs administrator access. Authenticate once in the real terminal,
    # then run non-interactively. A missing/expired sudo session must not
    # abort an otherwise valid PyInstaller build: the packaged app already
    # checks and can provision missing libraries on first launch.
    if command -v pkexec >/dev/null 2>&1 && [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then
        if pkexec "${installer[@]}"; then
            return
        fi
        echo "WARNING: Desktop authorization was unavailable. Skipping build-time Playwright OS dependency installation."
        echo "         The packaged app will verify Chromium libraries and request authorization on first launch if needed."
        return
    fi

    if command -v sudo >/dev/null 2>&1; then
        if [[ -t 0 ]]; then
            if ! sudo -v; then
                echo "WARNING: Administrator authentication was not completed. Skipping build-time Playwright OS dependency installation."
                echo "         The packaged app will verify Chromium libraries and request authorization on first launch if needed."
                return
            fi
        elif ! sudo -n true >/dev/null 2>&1; then
            echo "WARNING: No non-interactive administrator authorization is available. Skipping build-time Playwright OS dependency installation."
            echo "         The packaged app will verify Chromium libraries and request authorization on first launch if needed."
            return
        fi

        sudo -n "${installer[@]}"
        return
    fi

    echo "WARNING: Neither root access nor an administrator authorization helper is available."
    echo "         Skipping build-time Playwright OS dependency installation; the packaged app will check again on first launch."
}
ensure_build_prerequisites() {
    mkdir -p "$ROOT/build"
    install_system_prerequisites
    ensure_node_runtime

    if [[ "$BUILD_LINUX" == "1" ]]; then
        local probe_dir
        probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/storelimitless-venv-check.XXXXXX")"
        if ! python3 -m venv "$probe_dir/venv"; then
            rm -rf -- "$probe_dir"
            die "Python venv support is missing. Install the Python venv package for your interpreter, then retry."
        fi
        rm -rf -- "$probe_dir"
    fi
}

ensure_build_prerequisites

[[ -f "$SPEC" ]] || die "Missing PyInstaller spec: $SPEC"
[[ -f "$REQUIREMENTS" ]] || die "Missing requirements.txt: $REQUIREMENTS"
[[ -f "$CONFIG" ]] || die "Missing host configuration: $CONFIG"
[[ -f "$FRONTEND/package.json" ]] || die "Missing frontend/package.json"

# Validate the source HOST declaration, then make isolated per-variant source overlays.
# Each PyInstaller process gets a private copy of core/ with its own HOST literal.
python3 - "$CONFIG" <<'PY'
import pathlib, re, sys
path = pathlib.Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
pattern = re.compile(
    r'^HOST:\s*Literal\[\s*"LOCAL"\s*,\s*"CLOUD"\s*\]\s*=\s*"(?:LOCAL|CLOUD)"\s*(?:#.*)?$',
    re.MULTILINE,
)
if len(pattern.findall(text)) != 1:
    raise SystemExit(f"Expected exactly one HOST Literal assignment in {path}.")
PY

CORE_SOURCE_FINGERPRINT="$(
    find "$ROOT/core" -type f \
        ! -path '*/__pycache__/*' ! -name '*.pyc' ! -name '*.pyo' -print0 \
        | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}'
)"

create_host_config_overlay() {
    local os="$1"
    local host="$2"
    local overlay_root="$ROOT/build/host-configs/$os-$host-${CORE_SOURCE_FINGERPRINT:0:16}"
    if [[ -f "$overlay_root/.ready" && -f "$overlay_root/core/config.py" ]]; then
        if python3 - "$overlay_root/core/config.py" "$host" <<'PY'
import ast
import pathlib
import sys

path, expected = pathlib.Path(sys.argv[1]), sys.argv[2]
try:
    tree = ast.parse(path.read_text(encoding="utf-8"))
except (OSError, SyntaxError):
    raise SystemExit(1)

values = [
    node.value.value
    for node in ast.walk(tree)
    if isinstance(node, ast.AnnAssign)
    and isinstance(node.target, ast.Name)
    and node.target.id == "HOST"
    and isinstance(node.value, ast.Constant)
    and isinstance(node.value.value, str)
]
raise SystemExit(0 if values == [expected] else 1)
PY
        then
            echo "==> Reusing verified $os/$host source overlay"
            return
        fi

        echo "WARNING: Cached $os/$host overlay has the wrong or unreadable HOST value; rebuilding it."
        rm -f "$overlay_root/.ready"
    fi
    mkdir -p "$overlay_root"
    python3 - "$ROOT/core" "$overlay_root/core" "$host" <<'PY'
import ast, pathlib, re, shutil, sys
source, destination, host = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
shutil.copytree(
    source, destination, dirs_exist_ok=True,
    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
)
config = destination / "config.py"
text = config.read_text(encoding="utf-8")
pattern = re.compile(
    r'^(HOST:\s*Literal\[\s*"LOCAL"\s*,\s*"CLOUD"\s*\]\s*=\s*)"(?:LOCAL|CLOUD)"(\s*(?:#.*)?)$',
    re.MULTILINE,
)
updated, count = pattern.subn(lambda match: f'{match.group(1)}"{host}"{match.group(2)}', text)
if count != 1:
    raise SystemExit(f"Could not set HOST={host} in isolated config {config}; found {count} assignments.")
compile(updated, str(config), "exec")
values = [
    node.value.value
    for node in ast.walk(ast.parse(updated))
    if isinstance(node, ast.AnnAssign)
    and isinstance(node.target, ast.Name)
    and node.target.id == "HOST"
    and isinstance(node.value, ast.Constant)
    and isinstance(node.value.value, str)
]
if values != [host]:
    raise SystemExit(f"Host overlay validation failed: expected HOST={host}, found {values!r}.")
config.write_text(updated, encoding="utf-8")
print(f"Prepared isolated {host} config: {config}")
PY
    touch "$overlay_root/.ready"
}

for host in LOCAL CLOUD; do
    if [[ "$BUILD_LINUX" == "1" && ( "$DEFAULT_CLOUD_ONLY" != "1" || "$host" == "CLOUD" ) ]]; then
        create_host_config_overlay linux "$host"
    fi
    if [[ "$BUILD_WINDOWS" == "1" ]]; then
        create_host_config_overlay windows "$host"
    fi
done

linux_artifact_name() {
    printf 'StoreLimitlessServer.%s._%s' "$1" "$VERSION"
}

windows_artifact_name() {
    local host="$1"
    # Preserve the requested Windows LOCAL filename spelling exactly.
    if [[ "$host" == "LOCAL" ]]; then
        printf 'StoreLimitlessServer.LOCAL_%s.exe' "$VERSION"
    else
        printf 'StoreLimitlessServer.CLOUD._%s.exe' "$VERSION"
    fi
}

copy_if_changed() {
    local source="$1"
    local destination="$2"
    if [[ -f "$destination" ]] && cmp -s "$source" "$destination"; then
        return 0
    fi
    cp "$source" "$destination"
}

copy_local_to_sdk_bin() {
    local os="$1"
    local binary="$2"
    local sdk_dir="$SDK_BIN_ROOT/$os"
    local sdk_name

    mkdir -p "$sdk_dir"
    sdk_name="StoreLimitlessServer_$VERSION"
    [[ "$os" == "windows" ]] && sdk_name+=".exe"

    # Update only this versioned LOCAL executable. Preserve older SDK binaries.
    copy_if_changed "$binary" "$sdk_dir/$sdk_name"
    if [[ "$os" == "linux" ]]; then
        chmod +x "$sdk_dir/$sdk_name"
    fi

    echo "==> SDK LOCAL binary ready: $sdk_dir/$sdk_name"
}

echo "========================================"
echo "StoreLimitless Server Build"
echo "Version: $VERSION"
if [[ "$DEFAULT_CLOUD_ONLY" == "1" ]]; then
    echo "Linux server:   CLOUD only (default)"
    echo "Windows server: disabled"
else
    echo "Linux server:   $BUILD_LINUX (LOCAL + CLOUD)"
    echo "Windows server: $BUILD_WINDOWS (LOCAL + CLOUD)"
fi
echo "========================================"

mkdir -p "$ROOT/build" "$RELEASE_ROOT" "$SDK_BIN_ROOT"

# --------------------------------------------------
# Preserve prior releases and SDK binaries. New artifacts replace only the
# same versioned filename after a worker has generated and validated it.
# --------------------------------------------------

echo
echo "==> Preserving existing platform outputs and SDK binaries"
mkdir -p \
    "$LINUX_RELEASE_DIR" \
    "$WINDOWS_RELEASE_DIR" \
    "$SDK_BIN_ROOT/linux" \
    "$SDK_BIN_ROOT/windows"

# --------------------------------------------------
# Build the frontend once. Both HOST variants share the same browser assets;
# HOST changes server-side startup/hosting behavior in core/config.py.
# --------------------------------------------------

frontend_source_fingerprint() {
    python3 - "$FRONTEND" <<'PY'
import hashlib
import sys
from pathlib import Path

root = Path(sys.argv[1])
digest = hashlib.sha256()
ignored = {"node_modules", "dist", ".git", ".vercel", "coverage", ".cache", "__pycache__"}
for path in sorted(root.rglob("*")):
    if not path.is_file():
        continue
    relative = path.relative_to(root)
    if any(part in ignored for part in relative.parts):
        continue
    # Hash local Vite env files too (only their digest enters the marker),
    # because they can change the generated frontend bundle.
    if relative.suffix in {".log", ".pyc", ".pyo"}:
        continue
    digest.update(relative.as_posix().encode("utf-8") + b"\\0")
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
print(digest.hexdigest())
PY
}

echo
echo "==> Checking React frontend build cache"
FRONTEND_BUILD_MARKER="$ROOT/build/frontend-desktop.sha256"
FRONTEND_BUILD_FINGERPRINT="$(frontend_source_fingerprint)"
if [[ -f "$FRONTEND_BUILD_MARKER" \
    && "$(cat "$FRONTEND_BUILD_MARKER")" == "$FRONTEND_BUILD_FINGERPRINT" \
    && -f "$FRONTEND_DIST/index.html" \
    && -f "$FRONTEND_DIST/config.js" ]] \
    && grep -q 'src="/config.js"' "$FRONTEND_DIST/index.html"; then
    echo "==> Reusing unchanged frontend/dist output"
else
    echo "==> Building React frontend"
    (
        cd "$FRONTEND"
        if [[ "${STORELIMITLESS_FRONTEND_DEPS_READY:-0}" != "1" ]]; then
            npm install --prefer-offline --no-audit --no-fund
        fi
        env -u VITE_API_URL npm run build
    )
    [[ -f "$FRONTEND_DIST/index.html" ]] \
        || die "Frontend build failed: frontend/dist/index.html not found."
    [[ -f "$FRONTEND_DIST/config.js" ]] \
        || die "Frontend build failed: frontend/dist/config.js is missing; check frontend/public/config.js."
    grep -q 'src="/config.js"' "$FRONTEND_DIST/index.html" \
        || die "Frontend build failed: index.html does not load the runtime API config."
    printf '%s\n' "$FRONTEND_BUILD_FINGERPRINT" > "$FRONTEND_BUILD_MARKER"
fi
echo "==> Frontend build ready: $FRONTEND_DIST (runtime API configuration enabled)"

# --------------------------------------------------
# Prepare the Linux Python/PyInstaller environment once before launching workers.
# --------------------------------------------------

if [[ "$BUILD_LINUX" == "1" ]]; then
    echo
    echo "==> Preparing Linux build environment"

    LINUX_VENV="$ROOT/build/venv-linux"
    if [[ ! -x "$LINUX_VENV/bin/python" ]]; then
        echo "==> Creating the Linux build virtual environment"
        python3 -m venv "$LINUX_VENV"
    else
        echo "==> Reusing cached Linux build virtual environment"
    fi
    LINUX_PYTHON="$LINUX_VENV/bin/python"
    LINUX_DEPS_MARKER="$ROOT/build/linux-python-dependencies.sha256"
    LINUX_DEPS_FINGERPRINT="$(
        { sha256sum "$REQUIREMENTS"; "$LINUX_PYTHON" --version; } | sha256sum | awk '{print $1}'
    )"
    LINUX_PIP_CACHE_DIR="$ROOT/build/pip-cache-linux"
    mkdir -p "$LINUX_PIP_CACHE_DIR"
    if [[ ! -f "$LINUX_DEPS_MARKER" \
        || "$(cat "$LINUX_DEPS_MARKER")" != "$LINUX_DEPS_FINGERPRINT" ]] \
        || ! "$LINUX_PYTHON" -m pip show pyinstaller >/dev/null 2>&1; then
        echo "==> Installing only missing/changed Linux Python build dependencies"
        "$LINUX_PYTHON" -m pip install --prefer-binary --cache-dir "$LINUX_PIP_CACHE_DIR" -r "$REQUIREMENTS"
        "$LINUX_PYTHON" -m pip install --cache-dir "$LINUX_PIP_CACHE_DIR" pyinstaller
        printf '%s\n' "$LINUX_DEPS_FINGERPRINT" > "$LINUX_DEPS_MARKER"
    else
        echo "==> Reusing cached Linux Python dependencies"
        if ! "$LINUX_PYTHON" -m pip check; then
            echo "==> Repairing incomplete cached Linux Python dependencies"
            "$LINUX_PYTHON" -m pip install --prefer-binary --cache-dir "$LINUX_PIP_CACHE_DIR" -r "$REQUIREMENTS"
            "$LINUX_PYTHON" -m pip install --cache-dir "$LINUX_PIP_CACHE_DIR" pyinstaller
            printf '%s\n' "$LINUX_DEPS_FINGERPRINT" > "$LINUX_DEPS_MARKER"
        fi
    fi
    "$LINUX_PYTHON" -c 'from pathlib import Path; from playwright._impl._driver import compute_driver_executable; node, cli = compute_driver_executable(); assert Path(node).is_file() and Path(cli).is_file(), "Playwright Node driver is incomplete"; print("Playwright Python and bundled Node driver are ready.")'

    # Playwright's Chromium needs host shared libraries in addition to the
    # browser files downloaded on first server startup. Prepare them on
    # Debian/Ubuntu build hosts so the generated Linux executable can launch
    # its managed browser without a separate manual dependency step.
    if command -v apt-get >/dev/null 2>&1; then
        install_playwright_linux_dependencies "$LINUX_VENV/bin/python"
    fi

fi

# --------------------------------------------------
# Prepare the shared Wine/Windows Python/PyInstaller environment once before launching workers.
# --------------------------------------------------

if [[ "$BUILD_WINDOWS" == "1" ]]; then
    echo
    echo "==> Preparing Windows build environment using Wine"

    command -v wine >/dev/null 2>&1 \
        || command -v wine64 >/dev/null 2>&1 \
        || die "Wine is required. Install Wine before building the Windows server."
    command -v wineboot >/dev/null 2>&1 || die "wineboot is required."
    command -v winepath >/dev/null 2>&1 || die "winepath is required."
    command -v wget >/dev/null 2>&1 || die "wget is required to download Windows Python."

    if command -v wine >/dev/null 2>&1; then
        WINE_BIN="wine"
    else
        WINE_BIN="wine64"
    fi

    export WINEDEBUG=-all
    export WINEDLLOVERRIDES="mscoree,mshtml="
    export WINEPREFIX="$ROOT/build/wine-windows"
    export WINEARCH=win64
    mkdir -p "$WINEPREFIX"

    if [[ ! -f "$WINEPREFIX/system.reg" ]]; then
        echo "==> Initializing 64-bit Wine prefix"
        "$WINE_BIN" wineboot --init || die "Could not initialize the Wine prefix."
    fi
    "$WINE_BIN" wineboot --wait >/dev/null 2>&1 || true

    WINDOWS_PYTHON="$WINEPREFIX/drive_c/StoreLimitlessPython/python.exe"
    PYTHON_VERSION="3.13.7"
    PYTHON_INSTALLER="$ROOT/build/python-${PYTHON_VERSION}-amd64.exe"
    PYTHON_URL="https://www.python.org/ftp/python/${PYTHON_VERSION}/python-${PYTHON_VERSION}-amd64.exe"

    if [[ ! -f "$WINDOWS_PYTHON" ]]; then
        if [[ ! -s "$PYTHON_INSTALLER" ]]; then
            echo "==> Downloading Windows Python $PYTHON_VERSION"
            wget -q --show-progress "$PYTHON_URL" -O "$PYTHON_INSTALLER" \
                || die "Windows Python installer download failed."
        else
            echo "==> Reusing cached Windows Python installer: $PYTHON_INSTALLER"
        fi
        [[ -s "$PYTHON_INSTALLER" ]] || die "Windows Python installer download was empty."
        file "$PYTHON_INSTALLER" | grep -qi 'PE32' \
            || die "Downloaded Python installer is not a Windows executable."

        echo "==> Installing Windows Python"
        "$WINE_BIN" "$PYTHON_INSTALLER" \
            /quiet \
            InstallAllUsers=0 \
            TargetDir='C:\StoreLimitlessPython' \
            PrependPath=0 \
            Include_pip=1 \
            Include_test=0 \
            || die "Windows Python installation failed."
        "$WINE_BIN" wineboot --wait >/dev/null 2>&1 || true
    fi

    [[ -f "$WINDOWS_PYTHON" ]] || die "Windows Python was not found after installation."
    echo "==> Windows Python:"
    "$WINE_BIN" "$WINDOWS_PYTHON" --version

    if ! "$WINE_BIN" "$WINDOWS_PYTHON" -m pip --version >/dev/null 2>&1; then
        echo "==> pip is missing; attempting to bootstrap it with ensurepip"
        "$WINE_BIN" "$WINDOWS_PYTHON" -m ensurepip --upgrade || true
    fi

    if ! "$WINE_BIN" "$WINDOWS_PYTHON" -m pip --version >/dev/null 2>&1; then
        echo "==> ensurepip did not provide pip; downloading get-pip.py"
        GET_PIP="$ROOT/build/get-pip.py"
        if [[ ! -s "$GET_PIP" ]]; then
            wget -q --show-progress "https://bootstrap.pypa.io/get-pip.py" -O "$GET_PIP" \
                || die "Could not download get-pip.py."
        else
            echo "==> Reusing cached get-pip.py"
        fi
        [[ -s "$GET_PIP" ]] || die "get-pip.py download was empty."
        GET_PIP_WINDOWS="$(winepath -w "$GET_PIP")"
        "$WINE_BIN" "$WINDOWS_PYTHON" "$GET_PIP_WINDOWS" \
            || die "Could not bootstrap pip for Windows Python."
    fi

    "$WINE_BIN" "$WINDOWS_PYTHON" -m pip --version \
        || die "pip is still unavailable in the Windows Python installation."

    WINDOWS_DEPS_MARKER="$ROOT/build/windows-python-dependencies.sha256"
    WINDOWS_DEPS_FINGERPRINT="$(
        { sha256sum "$REQUIREMENTS"; printf '%s\n' "$PYTHON_VERSION" "libtorrent-windows-dll" "pyinstaller"; } \
            | sha256sum | awk '{print $1}'
    )"
    WINDOWS_DEPS_READY=0
    if [[ -f "$WINDOWS_DEPS_MARKER" ]] \
        && [[ "$(cat "$WINDOWS_DEPS_MARKER")" == "$WINDOWS_DEPS_FINGERPRINT" ]] \
        && "$WINE_BIN" "$WINDOWS_PYTHON" -m pip show pyinstaller >/dev/null 2>&1 \
        && "$WINE_BIN" "$WINDOWS_PYTHON" -m pip check >/dev/null 2>&1 \
        && "$WINE_BIN" "$WINDOWS_PYTHON" -c 'import libtorrent' >/dev/null 2>&1; then
        WINDOWS_DEPS_READY=1
    fi
    if [[ "$WINDOWS_DEPS_READY" == "1" ]]; then
        echo "==> Reusing cached Windows Python dependencies"
    else
        echo "==> Installing missing/changed Windows Python dependencies"
        "$WINE_BIN" "$WINDOWS_PYTHON" -m pip install --upgrade pip
        WINDOWS_REQUIREMENTS="$(winepath -w "$REQUIREMENTS")"
        "$WINE_BIN" "$WINDOWS_PYTHON" -m pip install -r "$WINDOWS_REQUIREMENTS"
        "$WINE_BIN" "$WINDOWS_PYTHON" -m pip install libtorrent-windows-dll
        if ! "$WINE_BIN" "$WINDOWS_PYTHON" -c 'import libtorrent; print("libtorrent", libtorrent.version)'; then
            die "Windows libtorrent could not load its native DLL dependencies."
        fi
        "$WINE_BIN" "$WINDOWS_PYTHON" -m pip install pyinstaller
        printf '%s\n' "$WINDOWS_DEPS_FINGERPRINT" > "$WINDOWS_DEPS_MARKER"
    fi
    "$WINE_BIN" "$WINDOWS_PYTHON" -c 'from pathlib import Path; from playwright._impl._driver import compute_driver_executable; node, cli = compute_driver_executable(); assert Path(node).is_file() and Path(cli).is_file(), "Playwright Node driver is incomplete"; print("Playwright Python and bundled Node driver are ready.")'
    echo "==> Windows PyInstaller:"
    "$WINE_BIN" "$WINDOWS_PYTHON" -m PyInstaller --version

    WINDOWS_SPEC="$(winepath -w "$SPEC")"

fi

# --------------------------------------------------
# Reuse a completed PyInstaller executable when every input and the complete
# installed Python environment still match. This avoids re-running Analysis
# and EXE packaging on no-op release builds.
# --------------------------------------------------
desktop_variant_fingerprint() {
    local os="$1"
    local host="$2"
    local include_frontend="$3"
    local -a python_command=()
    local overlay_root="$ROOT/build/host-configs/$os-$host-${CORE_SOURCE_FINGERPRINT:0:16}"
    local overlay_config="$overlay_root/core/config.py"
    if [[ "$os" == "linux" ]]; then
        python_command=("$LINUX_PYTHON")
    else
        python_command=("$WINE_BIN" "$WINDOWS_PYTHON")
    fi

    [[ -f "$overlay_config" ]] || die "Missing isolated $os/$host configuration: $overlay_config"
    python3 - "$overlay_config" "$host" <<'PY'
import ast
import pathlib
import sys

path, expected = pathlib.Path(sys.argv[1]), sys.argv[2]
tree = ast.parse(path.read_text(encoding="utf-8"))
values = [
    node.value.value
    for node in ast.walk(tree)
    if isinstance(node, ast.AnnAssign)
    and isinstance(node.target, ast.Name)
    and node.target.id == "HOST"
    and isinstance(node.value, ast.Constant)
    and isinstance(node.value.value, str)
]
if values != [expected]:
    raise SystemExit(f"Refusing to package HOST={expected}: {path} declares {values!r}.")
PY

    {
        printf '%s\n' "$os" "$host" "$include_frontend" "$VERSION" "$(uname -srm)"
        "${python_command[@]}" --version
        "${python_command[@]}" -m pip freeze
        if [[ "$os" == "windows" ]]; then "$WINE_BIN" --version; fi
        sha256sum "$SPEC" "$REQUIREMENTS" "$BUILD_SCRIPT" "$overlay_config"
        find "$ROOT/core" "$ROOT/backend" -type f \
            ! -path '*/__pycache__/*' ! -path '*/.pytest_cache/*' \
            ! -path '*/.mypy_cache/*' ! -path '*/.ruff_cache/*' \
            ! -name '*.pyc' ! -name '*.pyo' -print0 \
            | sort -z | xargs -0 -r sha256sum
        if [[ "$include_frontend" == "1" ]]; then
            find "$FRONTEND_DIST" -type f -print0 | sort -z | xargs -0 -r sha256sum
        fi
    } | sha256sum | awk '{print $1}'
}

BUILD_JOBS="$(printenv BUILD_JOBS || printf '4')"
[[ "$BUILD_JOBS" =~ ^[1-4]$ ]] \
    || die "BUILD_JOBS must be an integer from 1 to 4 (received '$BUILD_JOBS')."

build_linux_variant() {
    local host="$1"
    local overlay_root="$ROOT/build/host-configs/linux-$host-${CORE_SOURCE_FINGERPRINT:0:16}"
    local workpath="$ROOT/build/pyi-linux-$host"
    local distpath="$ROOT/build/dist-linux-$host"
    local binary="$distpath/StoreLimitlessServer"
    local output="$LINUX_RELEASE_DIR/$(linux_artifact_name "$host")"
    local include_frontend=0
    [[ "$host" == "LOCAL" ]] && include_frontend=1
    echo
    echo "==> [Linux/$host] Checking cached executable (worker PID $BASHPID)"
    mkdir -p "$workpath" "$distpath"
    local fingerprint_marker="$ROOT/build/pyinstaller-linux-$host-$VERSION.sha256"
    local fingerprint
    fingerprint="$(desktop_variant_fingerprint linux "$host" "$include_frontend")"
    if [[ -s "$binary" && -f "$fingerprint_marker" \
        && "$(cat "$fingerprint_marker")" == "$fingerprint" ]]; then
        file "$binary" | grep -q 'ELF .* executable' || die "Cached Linux HOST=$host executable is invalid."
        echo "==> [Linux/$host] Reusing unchanged PyInstaller executable"
    else
        echo "==> [Linux/$host] Packaging changed inputs"
        STORELIMITLESS_BUILD_HOST="$host" STORELIMITLESS_BUILD_CORE_ROOT="$overlay_root" INCLUDE_FRONTEND="$include_frontend" \
            "$LINUX_VENV/bin/python" -m PyInstaller \
            --noconfirm --workpath "$workpath" --distpath "$distpath" "$SPEC"
        [[ -f "$binary" ]] || die "Linux HOST=$host executable was not generated."
        file "$binary" | grep -q 'ELF .* executable' || die "Linux HOST=$host output is not an ELF executable."
        printf '%s\n' "$fingerprint" > "$fingerprint_marker"
    fi
    copy_if_changed "$binary" "$output"
    chmod +x "$output"
    echo "==> [Linux/$host] Ready: $output"
    if [[ "$host" == "LOCAL" ]]; then copy_local_to_sdk_bin linux "$binary"; fi
}

build_windows_variant() {
    local host="$1"
    local overlay_root="$ROOT/build/host-configs/windows-$host-${CORE_SOURCE_FINGERPRINT:0:16}"
    local overlay_windows
    local workpath_unix="$ROOT/build/pyi-windows-$host"
    local distpath_unix="$ROOT/build/dist-windows-$host"
    local workpath
    local distpath
    local binary="$distpath_unix/StoreLimitlessServer.exe"
    local output="$WINDOWS_RELEASE_DIR/$(windows_artifact_name "$host")"
    local include_frontend=0
    [[ "$host" == "LOCAL" ]] && include_frontend=1
    overlay_windows="$(winepath -w "$overlay_root")"
    workpath="$(winepath -w "$workpath_unix")"
    distpath="$(winepath -w "$distpath_unix")"
    echo
    echo "==> [Windows/$host] Checking cached executable (worker PID $BASHPID)"
    mkdir -p "$workpath_unix" "$distpath_unix"
    local fingerprint_marker="$ROOT/build/pyinstaller-windows-$host-$VERSION.sha256"
    local fingerprint
    fingerprint="$(desktop_variant_fingerprint windows "$host" "$include_frontend")"
    if [[ -s "$binary" && -f "$fingerprint_marker" \
        && "$(cat "$fingerprint_marker")" == "$fingerprint" ]]; then
        file "$binary" | grep -qi 'PE32' || die "Cached Windows HOST=$host executable is invalid."
        echo "==> [Windows/$host] Reusing unchanged PyInstaller executable"
    else
        echo "==> [Windows/$host] Packaging changed inputs"
        STORELIMITLESS_BUILD_HOST="$host" STORELIMITLESS_BUILD_CORE_ROOT="$overlay_windows" INCLUDE_FRONTEND="$include_frontend" \
            "$WINE_BIN" "$WINDOWS_PYTHON" -m PyInstaller \
            --noconfirm --workpath "$workpath" --distpath "$distpath" "$WINDOWS_SPEC"
        [[ -f "$binary" ]] || die "Windows HOST=$host executable was not generated."
        file "$binary" | grep -qi 'PE32' || die "Windows HOST=$host output is not a Windows executable."
        printf '%s\n' "$fingerprint" > "$fingerprint_marker"
    fi
    copy_if_changed "$binary" "$output"
    echo "==> [Windows/$host] Ready: $output"
    if [[ "$host" == "LOCAL" ]]; then copy_local_to_sdk_bin windows "$binary"; fi
}

wait_for_one_build() {
    if wait -n; then :; else BUILD_FAILED=1; fi
    RUNNING_BUILDS=$((RUNNING_BUILDS - 1))
}
BUILD_FAILED=0
RUNNING_BUILDS=0

# Interleave OS targets and enforce the worker limit before every launch.
# This guarantees RUNNING_BUILDS never exceeds BUILD_JOBS, even when one worker
# from the previous target pair is still running.
for host in LOCAL CLOUD; do
    if [[ "$BUILD_LINUX" == "1" && ( "$DEFAULT_CLOUD_ONLY" != "1" || "$host" == "CLOUD" ) ]]; then
        while (( RUNNING_BUILDS >= BUILD_JOBS )); do wait_for_one_build; done
        ( build_linux_variant "$host" ) &
        RUNNING_BUILDS=$((RUNNING_BUILDS + 1))
    fi

    if [[ "$BUILD_WINDOWS" == "1" ]]; then
        while (( RUNNING_BUILDS >= BUILD_JOBS )); do wait_for_one_build; done
        ( build_windows_variant "$host" ) &
        RUNNING_BUILDS=$((RUNNING_BUILDS + 1))
    fi
done
while (( RUNNING_BUILDS > 0 )); do wait_for_one_build; done
[[ "$BUILD_FAILED" == "0" ]] \
    || die "One or more desktop variant workers failed. Check build/logs/build-desktop.log for the failing target."


echo
echo "========================================"
echo "Build complete"
echo "========================================"

echo
echo "==> Linux release variants:"
if [[ -d "$LINUX_RELEASE_DIR" ]]; then
    find "$LINUX_RELEASE_DIR" -maxdepth 1 -type f -name 'StoreLimitlessServer*' -print | sort
fi

echo
echo "==> Windows release variants:"
if [[ -d "$WINDOWS_RELEASE_DIR" ]]; then
    find "$WINDOWS_RELEASE_DIR" -maxdepth 1 -type f -name 'StoreLimitlessServer*' -print | sort
fi

echo
echo "==> SDK LOCAL binaries:"
find "$SDK_BIN_ROOT" -maxdepth 2 -type f -name 'StoreLimitlessServer*' -print 2>/dev/null | sort || true

# Keep all reusable build state between runs. build/ contains the Linux
# virtualenv and pip cache, downloaded installers, Wine prefix, Windows Python
# environment, fingerprinted source overlays, and PyInstaller work/dist caches.
# Release directories and SDK binaries are also retained; only the same
# versioned artifact is replaced after a successful, validated build.
# frontend/node_modules and backend dependencies are retained as well.
echo
echo "==> Reusable build caches preserved"
echo "    - build/ (toolchains, pip caches, virtualenvs, Wine prefix, PyInstaller work/dist caches)"
echo "    - frontend/node_modules and frontend/dist (reused when source fingerprints match)"
echo "    - Python bytecode caches"
echo "==> Release executables are in build/releases/linux/ and build/releases/windows/"
echo "==> Selected release variants and LOCAL SDK binary copies are ready"
echo "==> Desktop build finished; build/logs/build-desktop.log has been retained"
