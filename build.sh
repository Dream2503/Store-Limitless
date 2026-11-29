#!/usr/bin/env bash
# Unified StoreLimitless release builder.
#
# Public entry point:
#   ./build.sh           Full desktop + Vercel frontend + Android release
#   ./build.sh frontend  Vercel frontend + Android only; preserve desktop assets
#   ./build.sh backend   All desktop variants + Android; leave Vercel unchanged
#   ./build.sh android    Android APK only; preserve all other release assets
#   ./build.sh proxy      Deploy only the Cloudflare CDN and WebDAV Workers
#
# All builders are kept under scripts/internal. Release publishing is performed
# here so the selected mode controls exactly which GitHub assets are replaced.

set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
VERSION="${VERSION:-0.1.0}"
GITHUB_RELEASE_TAG="${GITHUB_RELEASE_TAG:-v$VERSION}"
GITHUB_REPO="${GITHUB_REPO:-Dream2503/Store-Limitless}"
LOG_FILE="$ROOT/build/logs/build.log"

mkdir -p "$ROOT/build/logs"
exec > >(tee -a "$LOG_FILE") 2>&1

log() {
    printf '\n\033[1;32m==> %s\033[0m\n' "$*"
}

die() {
    printf '\n\033[1;31mERROR:\033[0m %s\n' "$*" >&2
    exit 1
}

on_error() {
    local status=$?
    printf '\n\033[1;31mUnified build failed\033[0m at line %s (exit %s).\n' "${BASH_LINENO[0]:-unknown}" "$status" >&2
    printf 'See %s for the complete output.\n' "$LOG_FILE" >&2
    exit "$status"
}
trap on_error ERR

usage() {
    cat <<'USAGE'
Usage:
  ./build.sh
      Build Linux LOCAL/CLOUD and Windows LOCAL/CLOUD executables,
      deploy the Vercel frontend, build Android, and publish all five assets.

  ./build.sh frontend
      Deploy the Vercel frontend and build Android. Replace only
      StoreLimitless.apk on the existing GitHub release; preserve all
      four Linux/Windows assets exactly as they are.

  ./build.sh backend
      Build all four Linux/Windows executables, leave Vercel unchanged,
      build Android, and publish all five release assets.

  ./build.sh proxy
      Deploy only the Cloudflare CDN and WebDAV Workers. No desktop/Android builds, frontend
      deployment or GitHub release publishing.

  ./build.sh android
      Build Android only and replace StoreLimitless.apk on the GitHub release.
      Preserve the four Linux/Windows assets and every other release asset.

Environment overrides:
  VERSION=0.1.0
  GITHUB_RELEASE_TAG=v0.1.0
  GITHUB_REPO=Dream2503/Store-Limitless
  BUILD_JOBS=4 (desktop PyInstaller workers; defaults to all four variants concurrently)
USAGE
}

MODE="all"
if [[ "$#" -gt 1 ]]; then
    usage
    die "Specify at most one mode."
fi
if [[ "$#" -eq 1 ]]; then
    MODE="$1"
fi

case "$MODE" in
    all)
        BUILD_DESKTOP=1
        VERCEL_MODE="frontend"
        PUBLISH_ALL=1
        ;;
    frontend)
        BUILD_DESKTOP=0
        VERCEL_MODE="frontend"
        PUBLISH_ALL=0
        ;;
    backend)
        BUILD_DESKTOP=1
        VERCEL_MODE=""
        PUBLISH_ALL=1
        ;;
    proxy)
        # Dispatch before desktop/Android prerequisites or GitHub release checks.
        log "Deploying Cloudflare CDN and WebDAV Workers"
        bash "$ROOT/scripts/internal/build-cloudflare.sh"
        exit 0
        ;;
    android)
        BUILD_DESKTOP=0
        VERCEL_MODE=""
        PUBLISH_ALL=0
        ;;
    -h|--help|help)
        usage
        exit 0
        ;;
    *)
        usage
        die "Unknown build mode '$MODE'. Use no argument, 'frontend', 'backend', 'proxy', or 'android'."
        ;;
esac

[[ "$VERSION" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]] \
    || die "Invalid VERSION '$VERSION'."
[[ "$GITHUB_RELEASE_TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] \
    || die "Invalid GITHUB_RELEASE_TAG '$GITHUB_RELEASE_TAG'."

DESKTOP_BUILDER="$ROOT/scripts/internal/build-desktop.sh"
VERCEL_BUILDER="$ROOT/scripts/internal/build-vercel.sh"
ANDROID_BUILDER="$ROOT/scripts/internal/build-android.sh"

for script in "$DESKTOP_BUILDER" "$VERCEL_BUILDER" "$ANDROID_BUILDER"; do
    [[ -f "$script" ]] || die "Required internal builder is missing: $script"
done
[[ -f "$ROOT/core/utils/env.py" ]] || die "Missing core/utils/env.py."
[[ -f "$ROOT/android/build_android.py" ]] || die "Missing android/build_android.py."

for tool in bash python3 gh; do
    command -v "$tool" >/dev/null 2>&1 || die "Required tool '$tool' is missing."
done

log "Checking GitHub authentication"
gh auth status --hostname github.com >/dev/null 2>&1 \
    || die "GitHub CLI is not authenticated. Run 'gh auth login' with access to $GITHUB_REPO."

export VERSION
export GITHUB_RELEASE_TAG
export GITHUB_REPO

frontend_node_supported() {
    command -v node >/dev/null 2>&1 || return 1
    command -v npm >/dev/null 2>&1 || return 1
    node --version 2>/dev/null | python3 -c '
import sys
try:
    parts = sys.stdin.read().strip().lstrip("v").split(".")
    major, minor = int(parts[0]), int(parts[1])
except (ValueError, IndexError):
    raise SystemExit(1)
supported = (major == 20 and minor >= 19) or (major == 22 and minor >= 12) or major > 22
raise SystemExit(0 if supported else 1)
'
}

ensure_frontend_node_runtime() {
    if frontend_node_supported; then
        return 0
    fi

    local candidate
    local previous_path="$PATH"
    for candidate in "$ROOT/build/node-runtime" "$ROOT/build/node-runtime-vercel"; do
        [[ -x "$candidate/bin/node" && -x "$candidate/bin/npm" ]] || continue
        export PATH="$candidate/bin:$previous_path"
        if frontend_node_supported; then
            log "Reusing cached Node $(node --version) and npm $(npm --version) from $candidate"
            return 0
        fi
    done
    export PATH="$previous_path"
    die "Node.js 20.19+ or 22.12+ is required. No compatible system or cached Node.js runtime was found."
}

prepare_frontend_dependencies() {
    local package_dir="$ROOT/frontend"
    local lockfile="$package_dir/package-lock.json"
    local marker="$ROOT/build/frontend-dependencies.sha256"
    local lock_hash

    ensure_frontend_node_runtime
    [[ -f "$lockfile" ]] || die "Missing frontend/package-lock.json."

    lock_hash="$(sha256sum "$package_dir/package.json" "$lockfile" | sha256sum | awk '{print $1}')"
    if [[ -x "$package_dir/node_modules/.bin/vite" && -f "$marker" ]] \
        && [[ "$(cat "$marker")" == "$lock_hash" ]]; then
        log "Reusing frontend dependencies matching package-lock.json"
    else
        log "Updating frontend dependencies in place (reusing node_modules and npm cache)"
        npm install --prefix "$package_dir" --prefer-offline --no-audit --no-fund
        printf '%s\n' "$lock_hash" > "$marker"
    fi

    export STORELIMITLESS_FRONTEND_DEPS_READY=1
}

if [[ "$BUILD_DESKTOP" == "1" || -n "$VERCEL_MODE" ]]; then
    prepare_frontend_dependencies
fi

linux_asset() {
    printf '%s' "$ROOT/build/releases/linux/StoreLimitlessServer.$1._$VERSION"
}

windows_asset() {
    if [[ "$1" == "LOCAL" ]]; then
        printf '%s' "$ROOT/build/releases/windows/StoreLimitlessServer.LOCAL_$VERSION.exe"
    else
        printf '%s' "$ROOT/build/releases/windows/StoreLimitlessServer.CLOUD._$VERSION.exe"
    fi
}

APK_ASSET="$ROOT/build/releases/android/StoreLimitless.apk"

desktop_release_assets() {
    printf '%s\n' \
        "$(linux_asset LOCAL)" \
        "$(linux_asset CLOUD)" \
        "$(windows_asset LOCAL)" \
        "$(windows_asset CLOUD)"
}

validate_existing_desktop_release_assets() {
    local asset
    local names
    local -a expected=()

    while IFS= read -r asset; do
        [[ -n "$asset" ]] && expected+=("${asset##*/}")
    done < <(desktop_release_assets)

    if ! names="$(gh release view "$GITHUB_RELEASE_TAG" --repo "$GITHUB_REPO" --json assets --jq '.assets[].name' 2>/dev/null)"; then
        die "Frontend-only mode does not rebuild desktop binaries. GitHub release '$GITHUB_RELEASE_TAG' must already exist with all four Linux/Windows assets. Run './build.sh' once first."
    fi

    for asset in "${expected[@]}"; do
        grep -Fqx -- "$asset" <<< "$names" \
            || die "Frontend-only mode will preserve desktop assets, but '$asset' is missing from release '$GITHUB_RELEASE_TAG'. Run './build.sh' to create the complete release."
    done
}

validate_desktop_outputs() {
    local linux_local linux_cloud windows_local windows_cloud

    linux_local="$(linux_asset LOCAL)"
    linux_cloud="$(linux_asset CLOUD)"
    windows_local="$(windows_asset LOCAL)"
    windows_cloud="$(windows_asset CLOUD)"

    for asset in "$linux_local" "$linux_cloud" "$windows_local" "$windows_cloud"; do
        [[ -s "$asset" ]] || die "Desktop release artifact is missing or empty: $asset"
    done

    file "$linux_local" | grep -q 'ELF .* executable' \
        || die "Linux LOCAL artifact is not an ELF executable: $linux_local"
    file "$linux_cloud" | grep -q 'ELF .* executable' \
        || die "Linux CLOUD artifact is not an ELF executable: $linux_cloud"
    file "$windows_local" | grep -qi 'PE32' \
        || die "Windows LOCAL artifact is not a PE executable: $windows_local"
    file "$windows_cloud" | grep -qi 'PE32' \
        || die "Windows CLOUD artifact is not a PE executable: $windows_cloud"

    log "All four Linux/Windows release artifacts passed file-type validation"
}

validate_android_output() {
    [[ -s "$APK_ASSET" ]] || die "Android APK is missing or empty: $APK_ASSET"

    python3 - "$APK_ASSET" <<'PY'
import sys
import zipfile

apk_path = sys.argv[1]
try:
    with zipfile.ZipFile(apk_path) as apk:
        names = set(apk.namelist())
        required = {
            "AndroidManifest.xml",
            "assets/runtime/mobile-env.json",
            "assets/runtime/postgres-ca.crt",
            "assets/runtime/build-info.json",
        }
        missing = required - names
        if missing:
            raise SystemExit(f"APK is missing required entries: {', '.join(sorted(missing))}")
        certificate = apk.read("assets/runtime/postgres-ca.crt")
        if not certificate.startswith(b"-----BEGIN CERTIFICATE-----") or b"-----END CERTIFICATE-----" not in certificate:
            raise SystemExit("APK contains an invalid Supabase root CA certificate.")
        import json
        build_info = json.loads(apk.read("assets/runtime/build-info.json"))
        for key in ("backendFingerprint", "frontendFingerprint"):
            value = build_info.get(key, "")
            if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
                raise SystemExit(f"APK contains an invalid Android runtime fingerprint: {key}.")
        if not any(name.startswith("lib/arm64-v8a/") for name in names):
            raise SystemExit("APK does not contain the ARM64 Android runtime.")
except zipfile.BadZipFile as error:
    raise SystemExit(f"Android APK is not a valid ZIP/APK archive: {error}") from error

print("Android APK, runtime configuration, Supabase CA, and ARM64 runtime verified.")
PY
}

ensure_github_release() {
    if gh release view "$GITHUB_RELEASE_TAG" --repo "$GITHUB_REPO" >/dev/null 2>&1; then
        log "Updating existing GitHub release $GITHUB_RELEASE_TAG"
    else
        log "Creating GitHub release $GITHUB_RELEASE_TAG"
        gh release create "$GITHUB_RELEASE_TAG" \
            --repo "$GITHUB_REPO" \
            --title "StoreLimitless $VERSION" \
            --generate-notes
    fi
}

verify_release_has_assets() {
    local names
    local name
    local -a expected=()

    if [[ "$PUBLISH_ALL" == "1" ]]; then
        while IFS= read -r asset; do
            [[ -n "$asset" ]] && expected+=("${asset##*/}")
        done < <(desktop_release_assets)
    fi
    expected+=("StoreLimitless.apk")

    names="$(gh release view "$GITHUB_RELEASE_TAG" --repo "$GITHUB_REPO" --json assets --jq '.assets[].name')"
    for name in "${expected[@]}"; do
        grep -Fqx -- "$name" <<< "$names" \
            || die "GitHub release verification failed: '$name' is not listed on '$GITHUB_RELEASE_TAG'."
    done
}

log "StoreLimitless unified release build"
printf 'Mode:    %s\n' "$MODE"
printf 'Version: %s\n' "$VERSION"
printf 'Release: %s\n' "$GITHUB_RELEASE_TAG"
printf 'Target:  %s\n' "$GITHUB_REPO"

if [[ "$MODE" == "frontend" ]]; then
    # Do this before deployment/building so frontend mode cannot create a
    # partial release or accidentally claim that desktop assets were rebuilt.
    validate_existing_desktop_release_assets
fi


# Run independent release stages together. Desktop packaging, Vercel's remote
# source deployment, and Android now use isolated build workspaces/caches.
WORKER_PIDS=()
WORKER_NAMES=()

start_worker() {
    local name="$1"
    shift
    log "Starting $name concurrently"
    "$@" &
    WORKER_PIDS+=("$!")
    WORKER_NAMES+=("$name")
}

wait_for_workers() {
    local failed=0
    local index
    local status

    for index in "${!WORKER_PIDS[@]}"; do
        if wait "${WORKER_PIDS[$index]}"; then
            log "${WORKER_NAMES[$index]} finished successfully"
        else
            status=$?
            log "${WORKER_NAMES[$index]} failed with exit code $status"
            failed=1
        fi
    done

    WORKER_PIDS=()
    WORKER_NAMES=()
    return "$failed"
}

if [[ "$BUILD_DESKTOP" == "1" ]]; then
    log "Scheduling all four Linux/Windows LOCAL/CLOUD builds"
    start_worker "Desktop Linux/Windows builds" bash "$DESKTOP_BUILDER" 1 1
else
    if [[ "$MODE" == "frontend" ]]; then
        log "Frontend-only mode: leaving Linux and Windows artifacts untouched"
    elif [[ "$MODE" == "android" ]]; then
        log "Android-only mode: skipping desktop builds and the Vercel frontend"
    fi
fi

if [[ -n "$VERCEL_MODE" ]]; then
    log "Scheduling Vercel frontend deployment"
    start_worker "Vercel frontend deployment" bash "$VERCEL_BUILDER" "$VERCEL_MODE" "$ROOT"
else
    log "Backend/Android mode: leaving the Vercel frontend unchanged"
fi

log "Scheduling Android release APK build"
start_worker "Android APK build" bash "$ANDROID_BUILDER"

if ! wait_for_workers; then
    die "One or more build stages failed. Check build/logs/build.log, build/logs/build-desktop.log, and the Android/Gradle output above. GitHub release publishing was skipped."
fi

validate_desktop_outputs_if_requested=0
if [[ "$BUILD_DESKTOP" == "1" ]]; then
    validate_desktop_outputs
fi
validate_android_output

ensure_github_release

if [[ "$PUBLISH_ALL" == "1" ]]; then
    validate_desktop_outputs

    RELEASE_ASSETS=()
    while IFS= read -r asset; do
        [[ -n "$asset" ]] && RELEASE_ASSETS+=("$asset")
    done < <(desktop_release_assets)
    RELEASE_ASSETS+=("$APK_ASSET")

    # Upload only the named build outputs. Preserve unrelated release assets.
    log "Publishing all five release assets to GitHub"
    gh release upload "$GITHUB_RELEASE_TAG" "${RELEASE_ASSETS[@]}" \
        --repo "$GITHUB_REPO" --clobber
else
    # --clobber replaces only this exact asset name. No other release asset is
    # deleted or re-uploaded in frontend-only or android-only mode.
    if [[ "$MODE" == "android" ]]; then
        log "Replacing only StoreLimitless.apk; preserving every other release asset"
    else
        log "Replacing only StoreLimitless.apk; preserving all four desktop assets"
    fi
    gh release upload "$GITHUB_RELEASE_TAG" "$APK_ASSET" \
        --repo "$GITHUB_REPO" --clobber
fi

verify_release_has_assets

printf '\n\033[1;32m============================================================\033[0m\n'
printf '\033[1;32m StoreLimitless %s build completed\033[0m\n' "$MODE"
printf '\033[1;32m============================================================\033[0m\n'
printf 'GitHub release: https://github.com/%s/releases/tag/%s\n' "$GITHUB_REPO" "$GITHUB_RELEASE_TAG"
printf 'Android APK:    %s\n' "$APK_ASSET"
if [[ "$PUBLISH_ALL" == "1" ]]; then
    printf 'Desktop assets: 2 Linux + 2 Windows\n'
else
    printf 'Desktop assets: unchanged\n'
fi
printf 'Log:            %s\n' "$LOG_FILE"
