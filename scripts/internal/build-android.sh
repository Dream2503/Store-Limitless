#!/usr/bin/env bash
#
# StoreLimitless Android release builder for Ubuntu/Debian Linux.
# Installs/downloads missing build tools, installs Android SDK packages,
# builds from local core/utils/env.py, and writes build/releases/android/StoreLimitless.apk.
#
# core/utils/env.py is parsed by android/build_android.py; this script never sources it.

set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "$BASH_SOURCE")/../.." && pwd)"
LOCAL_OPT="${ANDROID_BUILD_TOOLS_DIR:-$HOME/.local/opt/storelimitless-android}"
DOWNLOAD_CACHE="${ANDROID_BUILD_CACHE_DIR:-$HOME/.cache/storelimitless-android}"

GRADLE_VERSION="8.13"
GRADLE_SHA256="20f1b1176237254a6fc204d8434196fa11a4cfb387567519c61556e8710aed78"
NODE_VERSION="22.13.0"
ANDROID_CMDLINE_REVISION="15859902"
ANDROID_CMDLINE_SHA256="4e4c464f145a7512b57d088ac6c278c03c9eea610886b35a5e0804e74eedf583"
ANDROID_PLATFORM="android-36"
ANDROID_BUILD_TOOLS="36.0.0"

log() { printf '\n\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\n\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

on_error() {
    local status=$?
    printf '\n\033[1;31mBuild failed\033[0m at line %s (exit %s).\n' "${BASH_LINENO[0]:-unknown}" "$status" >&2
    printf 'Fix the reported issue and rerun ./build.sh.\n' >&2
    exit "$status"
}
trap on_error ERR

[[ "$(uname -s)" == "Linux" ]] || die "This script currently supports Linux (Ubuntu/Debian)."
[[ -f "$ROOT/core/utils/env.py" ]] || die "Missing core/utils/env.py. Run this from a complete StoreLimitless checkout."
[[ -f "$ROOT/android/build_android.py" ]] || die "Missing android/build_android.py. Pull the latest main branch."
mkdir -p "$LOCAL_OPT" "$DOWNLOAD_CACHE"

# System packages and Python
APT_GET="$(command -v apt-get || true)"
[[ -n "$APT_GET" ]] || die "apt-get was not found. This automatic installer currently targets Ubuntu/Debian."

if [[ "$(id -u)" -eq 0 ]]; then
    SUDO=()
    NEEDS_PRIVILEGE=0
elif command -v sudo >/dev/null 2>&1; then
    SUDO=(sudo)
    NEEDS_PRIVILEGE=1
else
    # Existing toolchains can still be reused without sudo. Fail only if a
    # missing system package actually needs to be installed.
    SUDO=()
    NEEDS_PRIVILEGE=1
fi

apt_package_installed() {
    dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q 'install ok installed'
}
install_apt_packages() {
    local package
    local -a missing=()
    for package in "$@"; do
        if ! apt_package_installed "$package"; then missing+=("$package"); fi
    done
    if [[ "${#missing[@]}" == "0" ]]; then log "System dependencies already installed"; return; fi
    if [[ "$NEEDS_PRIVILEGE" -eq 1 && "${#SUDO[@]}" -eq 0 ]]; then
        die "Missing system packages need administrator privileges: ${missing[*]}. Install them manually or rerun with sudo access."
    fi
    local package_lock_fd=""
    if command -v flock >/dev/null 2>&1; then
        mkdir -p "$ROOT/build"
        exec {package_lock_fd}>"$ROOT/build/system-package-install.lock"
        flock -x "$package_lock_fd"
        # The desktop worker may have installed these while Android waited.
        missing=()
        for package in "$@"; do
            apt_package_installed "$package" || missing+=("$package")
        done
        if [[ "${#missing[@]}" == "0" ]]; then
            log "System dependencies were installed by another parallel build stage"
            exec {package_lock_fd}>&-
            return
        fi
    fi

    log "Installing missing system packages: ${missing[*]}"
    "${SUDO[@]}" "$APT_GET" update
    "${SUDO[@]}" "$APT_GET" install -y --no-install-recommends "${missing[@]}"
    if [[ -n "$package_lock_fd" ]]; then
        exec {package_lock_fd}>&-
    fi
}
install_apt_packages ca-certificates curl wget unzip zip xz-utils tar python3 python3-venv python3-pip file

PYTHON_BIN="$(command -v python3 || true)"
[[ -n "$PYTHON_BIN" ]] || die "Python 3 could not be installed."
"$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit(f"Python 3.10+ required; found {sys.version.split()[0]}. Install a newer Python 3.")
print(f"Python {sys.version.split()[0]} is ready.")
PY

# Chaquopy's build interpreter must match the app's Python version exactly.
# The Android app is configured for Python 3.12, so keep this interpreter
# separate from the system's default python3 (which Ubuntu may need itself).
CHAQUOPY_PYTHON_VERSION="3.12"
CHAQUOPY_PYTHON_BIN="$(command -v "python${CHAQUOPY_PYTHON_VERSION}" || true)"

python_package_available() {
    local package="$1"
    local candidate
    candidate="$(apt-cache policy "$package" 2>/dev/null | awk '/Candidate:/ {print $2; exit}')"
    [[ -n "$candidate" && "$candidate" != "(none)" ]]
}

if [[ -z "$CHAQUOPY_PYTHON_BIN" ]]; then
    log "Python ${CHAQUOPY_PYTHON_VERSION} is required by Chaquopy; checking system packages"

    if python_package_available "python${CHAQUOPY_PYTHON_VERSION}"; then
        install_apt_packages "python${CHAQUOPY_PYTHON_VERSION}" "python${CHAQUOPY_PYTHON_VERSION}-venv"
    elif [[ -r /etc/os-release ]] && . /etc/os-release && [[ "${ID:-}" == "ubuntu" ]]; then
        # Ubuntu 22.04 does not ship Python 3.12 in its main repositories.
        # Use the maintained Deadsnakes PPA only when the Ubuntu archive
        # doesn't provide the requested interpreter.
        log "Python ${CHAQUOPY_PYTHON_VERSION} is not in the configured Ubuntu repositories; enabling Deadsnakes PPA"
        install_apt_packages software-properties-common
        command -v add-apt-repository >/dev/null 2>&1 || die "add-apt-repository is unavailable after installing software-properties-common."
        "${SUDO[@]}" add-apt-repository -y ppa:deadsnakes/ppa
        "${SUDO[@]}" "$APT_GET" update
        python_package_available "python${CHAQUOPY_PYTHON_VERSION}" || die "Python ${CHAQUOPY_PYTHON_VERSION} is not available for this Ubuntu release."
        install_apt_packages "python${CHAQUOPY_PYTHON_VERSION}" "python${CHAQUOPY_PYTHON_VERSION}-venv"
    else
        die "Python ${CHAQUOPY_PYTHON_VERSION} is required by Chaquopy, but no matching apt package is available. Install python${CHAQUOPY_PYTHON_VERSION} and python${CHAQUOPY_PYTHON_VERSION}-venv."
    fi

    CHAQUOPY_PYTHON_BIN="$(command -v "python${CHAQUOPY_PYTHON_VERSION}" || true)"
fi

[[ -n "$CHAQUOPY_PYTHON_BIN" && -x "$CHAQUOPY_PYTHON_BIN" ]] || die "Python ${CHAQUOPY_PYTHON_VERSION} was not installed correctly."
"$CHAQUOPY_PYTHON_BIN" - <<'PY'
import sys
if sys.version_info[:2] != (3, 12):
    raise SystemExit(
        f"Chaquopy requires Python 3.12, found {sys.version.split()[0]} "
        f"at {sys.executable}."
    )
print(f"Chaquopy build Python {sys.version.split()[0]} is ready.")
PY
CHAQUOPY_PYTHON_BIN="$(readlink -f "$CHAQUOPY_PYTHON_BIN")"
export CHAQUOPY_BUILD_PYTHON="$CHAQUOPY_PYTHON_BIN"
export PATH="$(dirname "$CHAQUOPY_PYTHON_BIN"):$PATH"

# JDK 17
jdk17_ok() {
    local java_bin="$1" javac_bin="$2"
    [[ -x "$java_bin" && -x "$javac_bin" ]] || return 1
    "$java_bin" -version 2>&1 | grep -Eq '"17([.]|")' || return 1
    "$javac_bin" -version 2>&1 | grep -Eq '^javac 17([.]|$)' || return 1
}
JAVA_HOME_CANDIDATE=""
if [[ -n "${JAVA_HOME:-}" ]] && jdk17_ok "$JAVA_HOME/bin/java" "$JAVA_HOME/bin/javac"; then
    JAVA_HOME_CANDIDATE="$JAVA_HOME"
elif command -v javac >/dev/null 2>&1; then
    JAVAC_REAL="$(readlink -f "$(command -v javac)")"
    CANDIDATE="${JAVAC_REAL%/bin/javac}"
    if jdk17_ok "$CANDIDATE/bin/java" "$CANDIDATE/bin/javac"; then JAVA_HOME_CANDIDATE="$CANDIDATE"; fi
fi
if [[ -z "$JAVA_HOME_CANDIDATE" ]]; then
    log "JDK 17 is missing or incompatible; installing OpenJDK 17"
    install_apt_packages openjdk-17-jdk-headless
    if command -v javac >/dev/null 2>&1; then
        JAVAC_REAL="$(readlink -f "$(command -v javac)")"
        CANDIDATE="${JAVAC_REAL%/bin/javac}"
        if jdk17_ok "$CANDIDATE/bin/java" "$CANDIDATE/bin/javac"; then JAVA_HOME_CANDIDATE="$CANDIDATE"; fi
    fi
    if [[ -z "$JAVA_HOME_CANDIDATE" ]]; then
        for candidate in /usr/lib/jvm/java-17-openjdk-* /usr/lib/jvm/temurin-17-*; do
            if [[ -d "$candidate" ]] && jdk17_ok "$candidate/bin/java" "$candidate/bin/javac"; then JAVA_HOME_CANDIDATE="$candidate"; break; fi
        done
    fi
fi
[[ -n "$JAVA_HOME_CANDIDATE" ]] || die "Could not locate a working JDK 17 after installation."
export JAVA_HOME="$JAVA_HOME_CANDIDATE"
export PATH="$JAVA_HOME/bin:$PATH"
log "Using JDK: $JAVA_HOME"
java -version 2>&1 | head -n 1

# Node.js 22.13+ and npm
node_version_supported() {
    command -v node >/dev/null 2>&1 || return 1
    command -v npm >/dev/null 2>&1 || return 1
    local version major minor
    version="$(node --version 2>/dev/null | sed 's/^v//')"
    major="${version%%.*}"
    minor="${version#*.}"
    minor="${minor%%.*}"
    [[ "$major" =~ ^[0-9]+$ && "$minor" =~ ^[0-9]+$ ]] || return 1
    (( major > 22 || (major == 22 && minor >= 13) ))
}
if node_version_supported; then
    log "Node.js $(node --version) and npm $(npm --version) are ready"
else
    case "$(uname -m)" in x86_64|amd64) NODE_ARCH="x64" ;; aarch64|arm64) NODE_ARCH="arm64" ;; *) die "Unsupported CPU architecture for automatic Node.js install: $(uname -m)" ;; esac
    NODE_ARCHIVE_NAME="node-v${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz"
    NODE_ARCHIVE="$DOWNLOAD_CACHE/$NODE_ARCHIVE_NAME"
    NODE_PREFIX="$LOCAL_OPT/node-v${NODE_VERSION}-linux-${NODE_ARCH}"
    if [[ ! -x "$NODE_PREFIX/bin/node" || ! -x "$NODE_PREFIX/bin/npm" ]]; then
        if [[ ! -s "$NODE_ARCHIVE" ]]; then
            log "Downloading Node.js v${NODE_VERSION} for ${NODE_ARCH}"
            curl -fL --retry 3 --retry-delay 2 "https://nodejs.org/dist/v${NODE_VERSION}/${NODE_ARCHIVE_NAME}" -o "$NODE_ARCHIVE"
        else
            log "Reusing cached Node.js archive: $NODE_ARCHIVE"
        fi
        NODE_SHA256="$(curl -fsSL --retry 3 "https://nodejs.org/dist/v${NODE_VERSION}/SHASUMS256.txt" | awk -v filename="$NODE_ARCHIVE_NAME" '$2 == filename {print $1; exit}')"
        [[ "$NODE_SHA256" =~ ^[a-fA-F0-9]{64}$ ]] || die "Could not obtain the official Node.js SHA-256 checksum."
        printf '%s  %s\n' "$NODE_SHA256" "$NODE_ARCHIVE" | sha256sum -c - || die "Node.js archive checksum verification failed."
        # The archive contains its versioned prefix. Extract into place without
        # deleting an existing partial or cached runtime directory.
        mkdir -p "$LOCAL_OPT"
        tar -xJf "$NODE_ARCHIVE" -C "$LOCAL_OPT"
    fi
    export PATH="$NODE_PREFIX/bin:$PATH"
    node_version_supported || die "Downloaded Node.js/npm did not pass the version check."
    log "Using downloaded Node.js $(node --version) and npm $(npm --version)"
fi

# Gradle 8.13 (required by Android Gradle Plugin 8.13.2)
GRADLE_BIN=""
if command -v gradle >/dev/null 2>&1; then
    INSTALLED_GRADLE_VERSION="$(gradle --version 2>/dev/null | awk '/^Gradle / {print $2; exit}')"
    if [[ "$INSTALLED_GRADLE_VERSION" == "$GRADLE_VERSION" ]]; then GRADLE_BIN="$(command -v gradle)"; fi
fi
if [[ -z "$GRADLE_BIN" ]]; then
    GRADLE_PREFIX="$LOCAL_OPT/gradle-$GRADLE_VERSION"
    GRADLE_BIN="$GRADLE_PREFIX/bin/gradle"
    if [[ ! -x "$GRADLE_BIN" ]]; then
        GRADLE_ARCHIVE="$DOWNLOAD_CACHE/gradle-${GRADLE_VERSION}-bin.zip"
        if [[ ! -s "$GRADLE_ARCHIVE" ]]; then
            log "Downloading Gradle ${GRADLE_VERSION}"
            curl -fL --retry 3 --retry-delay 2 "https://services.gradle.org/distributions/gradle-${GRADLE_VERSION}-bin.zip" -o "$GRADLE_ARCHIVE"
        else
            log "Reusing cached Gradle archive: $GRADLE_ARCHIVE"
        fi
        printf '%s  %s\n' "$GRADLE_SHA256" "$GRADLE_ARCHIVE" | sha256sum -c - || die "Gradle archive checksum verification failed."
        # Gradle archives already contain their versioned installation folder.
        # Unzip over an existing partial folder rather than deleting it.
        mkdir -p "$LOCAL_OPT"
        unzip -q -o "$GRADLE_ARCHIVE" -d "$LOCAL_OPT"
    fi
fi
[[ -x "$GRADLE_BIN" ]] || die "Gradle ${GRADLE_VERSION} could not be installed."
export GRADLE_CMD="$GRADLE_BIN"
log "Using Gradle $("$GRADLE_BIN" --version | awk '/^Gradle / {print $2; exit}')"

# Android SDK command-line tools and SDK packages
if [[ -n "${ANDROID_HOME:-}" ]]; then SDK_ROOT="$ANDROID_HOME"; elif [[ -n "${ANDROID_SDK_ROOT:-}" ]]; then SDK_ROOT="$ANDROID_SDK_ROOT"; else SDK_ROOT="$HOME/Android/Sdk"; fi
mkdir -p "$SDK_ROOT"
export ANDROID_HOME="$SDK_ROOT"
export ANDROID_SDK_ROOT="$SDK_ROOT"

SDKMANAGER=""
if [[ -x "$SDK_ROOT/cmdline-tools/latest/bin/sdkmanager" ]]; then
    SDKMANAGER="$SDK_ROOT/cmdline-tools/latest/bin/sdkmanager"
else
    for candidate in "$SDK_ROOT"/cmdline-tools/*/bin/sdkmanager; do
        if [[ -x "$candidate" ]]; then SDKMANAGER="$candidate"; break; fi
    done
fi
if [[ -z "$SDKMANAGER" ]] && command -v sdkmanager >/dev/null 2>&1; then SDKMANAGER="$(command -v sdkmanager)"; fi

if [[ -z "$SDKMANAGER" ]]; then
    CMDLINE_ARCHIVE="$DOWNLOAD_CACHE/commandlinetools-linux-${ANDROID_CMDLINE_REVISION}_latest.zip"
    CMDLINE_URL="https://dl.google.com/android/repository/commandlinetools-linux-${ANDROID_CMDLINE_REVISION}_latest.zip"
    if [[ ! -s "$CMDLINE_ARCHIVE" ]]; then
        log "Downloading Android SDK command-line tools"
        curl -fL --retry 3 --retry-delay 2 "$CMDLINE_URL" -o "$CMDLINE_ARCHIVE"
    else
        log "Reusing cached Android command-line tools archive: $CMDLINE_ARCHIVE"
    fi
    printf '%s  %s\n' "$ANDROID_CMDLINE_SHA256" "$CMDLINE_ARCHIVE" | sha256sum -c - || die "Android command-line tools archive checksum verification failed."
    TEMP_SDK_DIR="$(mktemp -d "$LOCAL_OPT/.android-tools.XXXXXX")"
    unzip -q "$CMDLINE_ARCHIVE" -d "$TEMP_SDK_DIR"
    [[ -x "$TEMP_SDK_DIR/cmdline-tools/bin/sdkmanager" ]] || die "Android tools archive has an unexpected layout."
    # Keep the existing SDK command-line-tools directory and layer the
    # verified archive over it. Existing SDK files are never purged.
    mkdir -p "$SDK_ROOT/cmdline-tools/latest"
    cp -a "$TEMP_SDK_DIR/cmdline-tools/." "$SDK_ROOT/cmdline-tools/latest/"
    rm -rf -- "$TEMP_SDK_DIR"
    SDKMANAGER="$SDK_ROOT/cmdline-tools/latest/bin/sdkmanager"
fi
[[ -x "$SDKMANAGER" ]] || die "Android SDK sdkmanager was not found."
export PATH="$(dirname "$SDKMANAGER"):$SDK_ROOT/platform-tools:$SDK_ROOT/cmdline-tools/latest/bin:$PATH"

log "Accepting Android SDK licences"
# sdkmanager may close stdin immediately after accepting every licence.
# That makes `yes` exit with SIGPIPE (141), which must not fail this build.
# Run the pipeline in an if-condition so the ERR trap does not treat that
# expected SIGPIPE as a fatal error, then inspect sdkmanager's status only.
if yes | "$SDKMANAGER" --sdk_root="$SDK_ROOT" --licenses; then
    LICENSE_STATUS=0
else
    LICENSE_STATUS=${PIPESTATUS[1]}
fi
(( LICENSE_STATUS == 0 )) || die "Android SDK licence acceptance failed (sdkmanager exit ${LICENSE_STATUS})."

log "Checking Android SDK packages"
if [[ ! -d "$SDK_ROOT/platform-tools" \
    || ! -d "$SDK_ROOT/platforms/${ANDROID_PLATFORM}" \
    || ! -d "$SDK_ROOT/build-tools/${ANDROID_BUILD_TOOLS}" ]]; then
    "$SDKMANAGER" --sdk_root="$SDK_ROOT" --install "platform-tools" "platforms;${ANDROID_PLATFORM}" "build-tools;${ANDROID_BUILD_TOOLS}"
else
    log "Android SDK platform and build-tools are already installed"
fi
[[ -d "$SDK_ROOT/platforms/${ANDROID_PLATFORM}" ]] || die "Android SDK platform ${ANDROID_PLATFORM} was not installed."
[[ -d "$SDK_ROOT/build-tools/${ANDROID_BUILD_TOOLS}" ]] || die "Android Build Tools ${ANDROID_BUILD_TOOLS} were not installed."

# Build using the local env.py literals
log "Checking local environment source"
"$PYTHON_BIN" - <<'PY'
from pathlib import Path
path = Path("core/utils/env.py")
if not path.is_file():
    raise SystemExit("core/utils/env.py is missing.")
compile(path.read_text(encoding="utf-8"), str(path), "exec")
print("core/utils/env.py exists and has valid Python syntax.")
PY

log "Building StoreLimitless Android release"
cd "$ROOT"

# Retain outputs from older build layouts. The active Gradle output now lives
# under build/android/gradle; legacy directories may contain useful caches or
# user build files, so the release builder leaves them untouched.
"$PYTHON_BIN" android/build_android.py

APK="$ROOT/build/releases/android/StoreLimitless.apk"
[[ -s "$APK" ]] || die "Build did not create build/releases/android/StoreLimitless.apk."
"$PYTHON_BIN" - "$APK" <<'PY'
import sys
import zipfile
apk = sys.argv[1]
with zipfile.ZipFile(apk) as archive:
    names = set(archive.namelist())
    required = {
        "AndroidManifest.xml",
        "assets/runtime/mobile-env.json",
        "assets/runtime/postgres-ca.crt",
        "assets/runtime/build-info.json",
    }
    missing = required - names
    if missing:
        raise SystemExit(f"APK is missing: {', '.join(sorted(missing))}")

    certificate = archive.read("assets/runtime/postgres-ca.crt")
    if (
        not certificate.startswith(b"-----BEGIN CERTIFICATE-----")
        or b"-----END CERTIFICATE-----" not in certificate
    ):
        raise SystemExit("APK contains an invalid bundled Supabase root CA PEM.")

    import json
    build_info = json.loads(archive.read("assets/runtime/build-info.json"))
    for key in ("backendFingerprint", "frontendFingerprint"):
        value = build_info.get(key, "")
        if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
            raise SystemExit(f"APK contains an invalid Android runtime fingerprint: {key}.")

    if not any(name.startswith("lib/arm64-v8a/") for name in names):
        raise SystemExit("APK does not contain the ARM64 Android runtime.")
print("APK archive, ARM64 runtime, private environment asset, and Supabase CA verified.")
PY

APK_SIZE="$(du -h "$APK" | awk '{print $1}')"
APK_SHA256="$(sha256sum "$APK" | awk '{print $1}')"
printf '\n\033[1;32m============================================================\033[0m\n'
printf '\033[1;32m StoreLimitless Android release build completed\033[0m\n'
printf '\033[1;32m============================================================\033[0m\n'
printf 'APK:    %s\n' "$APK"
printf 'Size:   %s\n' "$APK_SIZE"
printf 'SHA256: %s\n' "$APK_SHA256"
printf '\nInstall with:\n  adb install -r "%s"\n' "$APK"
printf '\nWARNING: This testing APK embeds credentials from core/utils/env.py.\n'
printf 'Keep it private. Anyone who obtains the APK can extract those credentials.\n'
