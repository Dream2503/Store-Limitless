#!/usr/bin/env bash
# Unified StoreLimitless release builder.
#
# Public entry point:
#   ./build.sh           Pull and build affected targets only
#   ./build.sh all       Full desktop + Vercel frontend + Android release
#   ./build.sh frontend  Vercel frontend only
#   ./build.sh backend   All desktop variants + Android; leave Vercel unchanged
#   ./build.sh android    Android APK only; preserve all other release assets
#   ./build.sh proxy      Deploy only the Cloudflare CDN Worker
#
# All builders are kept under scripts/internal. Release publishing is performed
# here so the selected mode controls exactly which GitHub assets are replaced.

set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# A Linux subreaper owns this invocation before any dependency preparation,
# workers or uploaders start. Preserve the foreground terminal for sudo/CLI tools.
if [[ "${STORELIMITLESS_BUILD_SUPERVISED:-}" != "1" && "$(uname -s)" == "Linux" ]]; then
    exec python3 "$ROOT/scripts/internal/build-supervisor.py" "$ROOT/build.sh" "$@"
fi
VERSION="${VERSION:-0.1.0}"
GITHUB_RELEASE_TAG="${GITHUB_RELEASE_TAG:-v$VERSION}"
GITHUB_REPO="${GITHUB_REPO:-Dream2503/Store-Limitless}"
LOG_FILE="$ROOT/build/logs/build.log"

# Hold the same lock across pull, re-execution and all selected builds.
case "${1:-auto}" in
    auto|all|frontend|backend|android|web|proxy|organize)
        if [[ "${STORELIMITLESS_PULL_ROOT:-}" == "$ROOT" ]]; then
            BEFORE_PULL="$STORELIMITLESS_BEFORE_PULL"
            unset STORELIMITLESS_PULL_ROOT STORELIMITLESS_BEFORE_PULL
            flock -n 9 || { echo "Build lock was lost." >&2; exit 1; }
        else
            mkdir -p "$ROOT/build/logs"
            command -v flock >/dev/null 2>&1 || { echo "flock is required." >&2; exit 1; }
            exec 9>"$ROOT/build/unified-build.lock"
            flock -n 9 || { echo "Another StoreLimitless build or organizer is running." >&2; exit 1; }
            if [[ "${1:-auto}" != "organize" && "$#" -le 1 ]]; then
                if ! git -C "$ROOT" diff --quiet HEAD --; then
                    echo "Tracked local changes exist. Commit or stash them before building; nothing was overwritten." >&2
                    exit 1
                fi
                BEFORE_PULL="$(git -C "$ROOT" rev-parse HEAD)"
                export VERSION GITHUB_REPO GITHUB_RELEASE_TAG
                python3 "$ROOT/scripts/internal/build-plan.py" init "$ROOT" "$BEFORE_PULL"
                case "${BUILD_PULL:-1}" in
                    1)
                        echo "==> git pull --ff-only"
                        git -C "$ROOT" pull --ff-only 2>&1 | tee -a "$LOG_FILE"
                        ;;
                    0) echo "==> BUILD_PULL=0: using current checkout" ;;
                    *) echo "BUILD_PULL must be 0 or 1." >&2; exit 1 ;;
                esac
                # A pull may update this very script or the planner.
                export STORELIMITLESS_PULL_ROOT="$ROOT" STORELIMITLESS_BEFORE_PULL="$BEFORE_PULL"
                exec bash "$ROOT/build.sh" "$@"
            fi
        fi
        ;;
esac

organize_local_layout() {
    python3 - "$ROOT" <<'PY_LAYOUT'
"""Relocate known legacy local build paths without overwriting user data."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys

ROOT = Path(sys.argv[1]).resolve()
BUILD = ROOT / "build"


def exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def tracked(path: Path) -> bool:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--", path.relative_to(ROOT).as_posix()],
        check=True, capture_output=True, text=True,
    )
    return bool(result.stdout.strip())


def main() -> None:
    BUILD.mkdir(exist_ok=True)
    archive = None

    def relocate(source: Path, destination: Path | None = None) -> None:
        nonlocal archive
        if not exists(source):
            return
        if tracked(source):
            print(f"Skipped tracked source: {source.relative_to(ROOT)}")
            return
        if destination is None or exists(destination):
            if archive is None:
                archive = Path(tempfile.mkdtemp(prefix="legacy-", dir=BUILD))
            destination = archive / source.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        print(f"Moved {source.relative_to(ROOT)} -> {destination.relative_to(ROOT)}")

    old_android = ROOT / ".android-build"
    new_android = BUILD / "android"
    # Preserve the highest Android version counter when both workspaces exist.
    if old_android.is_dir() and new_android.is_dir():
        def read_version(directory):
            try:
                return int((directory / "android-version-code.txt").read_text(encoding="ascii"))
            except (OSError, ValueError):
                return 0
        if read_version(old_android) > read_version(new_android):
            (new_android / "android-version-code.txt").write_text(
                str(read_version(old_android)) + "\n", encoding="ascii")
            (new_android / "android-version-fingerprint.txt").unlink(missing_ok=True)
    relocate(old_android, new_android)
    relocate(ROOT / "releases", BUILD / "releases")
    for name in ("build.log", "build-desktop.log"):
        relocate(ROOT / name, BUILD / "logs" / name)
    # Backups can contain a genuine project link. Delete only empty directories.
    for backup in sorted(ROOT.glob(".vercel-context-backup.*")):
        if backup.is_dir() and not backup.is_symlink() and not any(backup.iterdir()) and not tracked(backup):
            backup.rmdir()
            print(f"Removed empty backup: {backup.name}")
        else:
            relocate(backup, BUILD / "vercel" / backup.name.replace(".vercel-context-backup.", "context-backup."))
    for backup in sorted(ROOT.glob(".vercelignore.backup.*")):
        relocate(backup, BUILD / "vercel" / backup.name.lstrip("."))
    # Old Gradle Sync put web output beside tracked licenses.
    assets = ROOT / "android" / "app" / "src" / "main" / "assets"
    for name in ("assets", "config.js", "index.html", "vite.svg"):
        relocate(assets / name)
    relocate(ROOT / "android" / "pyaes")
    relocate(ROOT / "android" / ".gradle", BUILD / "android" / "project-cache")
    relocate(ROOT / "android" / "build")
    relocate(ROOT / "android" / "app" / "build")
    print("Local layout organized. Credentials, runtime data, SDK and tracked source retained.")


if __name__ == "__main__":
    main()
PY_LAYOUT
}

# A standalone cleanup does not build, deploy, or publish.
if [[ "${1:-}" == "organize" && "$#" == 1 ]]; then
    organize_local_layout
    exit 0
fi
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
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
cleanup_ready_dir() {
    if [[ -n "${STORELIMITLESS_READY_DIR:-}" && "$STORELIMITLESS_READY_DIR" == "$ROOT/build/release-ready."* ]]; then
        rm -rf -- "$STORELIMITLESS_READY_DIR"
    fi
}
trap cleanup_ready_dir EXIT

usage() {
    cat <<'USAGE'
Usage:
  ./build.sh
      Pull the tracked Git branch, then build only affected targets.
      Retry unfinished targets; exit if there is nothing to build.

  ./build.sh all
      Explicit full desktop + Android + website release.

  ./build.sh web
      Deploy only the Vercel website; do not rebuild or upload binaries.

  ./build.sh frontend
      Deploy only the Vercel frontend; same as web.

  ./build.sh backend
      Build all four Linux/Windows executables, leave Vercel unchanged,
      build Android, and validate all five local artifacts.

  ./build.sh proxy
      Deploy only the Cloudflare CDN Worker. No desktop/Android builds, frontend
      deployment or GitHub release publishing.

  ./build.sh organize
      Relocate old generated files into build/ without building or publishing.

  ./build.sh android
      Build Android only; preserve the four Linux/Windows artifacts.

Environment overrides:
  VERSION=0.1.0
  GITHUB_RELEASE_TAG=v0.1.0
  GITHUB_REPO=Dream2503/Store-Limitless
  BUILD_JOBS=4 (desktop PyInstaller workers; defaults to all four variants concurrently)
  BUILD_PUBLISH=auto (publish to writable public or private repositories; 0 = local output, 1 = require publication)
  BUILD_PULL=0 (optional: skip git pull and use the current checkout)
USAGE
}

MODE="${1:-auto}"
if [[ "$#" -gt 1 ]]; then usage; die "Specify at most one mode."; fi
case "$MODE" in
    auto|all|web|frontend|backend|android|proxy) ;;
    -h|--help|help) usage; exit 0 ;;
    *) usage; die "Unknown build mode '$MODE'." ;;
esac
BUILD_HEAD="$(git -C "$ROOT" rev-parse HEAD)"
PLAN="$ROOT/scripts/internal/build-plan.py"
export VERSION GITHUB_REPO GITHUB_RELEASE_TAG
log "Git changes: ${BEFORE_PULL:0:12} -> ${BUILD_HEAD:0:12}"
git -C "$ROOT" diff --name-status --no-renames "$BEFORE_PULL" "$BUILD_HEAD" --
if [[ "$MODE" == "auto" ]]; then
    TARGETS="$(python3 "$PLAN" plan "$ROOT" "$BUILD_HEAD")"
else
    case "$MODE" in
        all) TARGETS="desktop-local desktop-cloud android web" ;;
        frontend|web) TARGETS="web" ;;
        backend) TARGETS="desktop-local desktop-cloud android" ;;
        android) TARGETS="android" ;;
        proxy) TARGETS="proxy" ;;
    esac
fi
if [[ -z "$TARGETS" ]]; then
    log "Already up to date; no affected or unfinished build targets."
    exit 0
fi
log "Selected targets: $TARGETS"
# A forced build is also pending until its outputs are verified.
python3 "$PLAN" pending "$ROOT" "$BUILD_HEAD" $TARGETS
BUILD_LOCAL=0 BUILD_CLOUD=0 BUILD_ANDROID=0 BUILD_PROXY=0 BUILD_DESKTOP=0
VERCEL_MODE=""
for target in $TARGETS; do
    case "$target" in
        desktop-local) BUILD_LOCAL=1; BUILD_DESKTOP=1 ;;
        desktop-cloud) BUILD_CLOUD=1; BUILD_DESKTOP=1 ;;
        android) BUILD_ANDROID=1 ;;
        web) VERCEL_MODE="frontend" ;;
        proxy) BUILD_PROXY=1 ;;
        *) die "Unexpected target '$target'" ;;
    esac
done
if [[ "$BUILD_DESKTOP" == "1" || "$BUILD_ANDROID" == "1" ]]; then organize_local_layout; fi

mark_targets() {
    python3 "$PLAN" mark "$ROOT" "$BUILD_HEAD" "$@"
}
deploy_proxy_and_mark() {
    local deploy_python="${STORELIMITLESS_DEPLOY_PYTHON:-python3}"
    if [[ -z "${STORELIMITLESS_DEPLOY_PYTHON:-}" && -x "$ROOT/.venv/bin/python" ]]; then
        deploy_python="$ROOT/.venv/bin/python"
    fi
    "$deploy_python" "$ROOT/scripts/internal/deploy-cloudflare.py" || return $?
    mark_targets proxy
}
deploy_web_and_mark() {
    bash "$VERCEL_BUILDER" frontend "$ROOT" || return $?
    mark_targets web
}

[[ "$VERSION" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]] \
    || die "Invalid VERSION '$VERSION'."
[[ "$GITHUB_RELEASE_TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] \
    || die "Invalid GITHUB_RELEASE_TAG '$GITHUB_RELEASE_TAG'."

DESKTOP_BUILDER="$ROOT/scripts/internal/build-desktop.sh"
VERCEL_BUILDER="$ROOT/scripts/internal/build-vercel.sh"
ANDROID_BUILDER="$ROOT/scripts/internal/build-android.sh"

[[ "$BUILD_DESKTOP" == "0" || -f "$DESKTOP_BUILDER" ]] || die "Missing desktop builder."
[[ -z "$VERCEL_MODE" || -f "$VERCEL_BUILDER" ]] || die "Missing Vercel builder."
[[ "$BUILD_ANDROID" == "0" || -f "$ANDROID_BUILDER" ]] || die "Missing Android builder."
PUBLISH_RELEASE=0
if [[ "$BUILD_DESKTOP" == "1" || "$BUILD_ANDROID" == "1" ]]; then
    [[ -f "$ROOT/core/utils/env.py" ]] || die "Missing core/utils/env.py."
    for tool in bash python3 git; do
        command -v "$tool" >/dev/null 2>&1 || die "Required tool '$tool' is missing."
    done

# The operator explicitly permits public or private release publication.
# Packaged credentials are extractable; use BUILD_PUBLISH=0 for local-only builds.
release_repo_writable() {
    local permission
    command -v gh >/dev/null 2>&1 || return 1
    gh auth status --hostname github.com >/dev/null 2>&1 || return 1
    permission="$(gh repo view "$GITHUB_REPO" --json viewerPermission --jq .viewerPermission 2>/dev/null)" || return 1
    case "$permission" in
        ADMIN|MAINTAIN|WRITE) return 0 ;;
        *) return 1 ;;
    esac
}
BUILD_PUBLISH="${BUILD_PUBLISH:-auto}"
case "$BUILD_PUBLISH" in
    auto|0|1) ;;
    *) die "BUILD_PUBLISH must be auto, 0 or 1." ;;
esac
PUBLISH_RELEASE=0
if [[ "$BUILD_PUBLISH" != "0" ]]; then
    if release_repo_writable; then
        PUBLISH_RELEASE=1
    elif [[ "$BUILD_PUBLISH" == "1" ]]; then
        die "Publishing binaries requires an authenticated writable GitHub repository."
    else
        log "Release publishing disabled: GitHub authentication or repository write permission could not be verified. Building local artifacts."
    fi
fi

fi

export VERSION
export GITHUB_RELEASE_TAG
export GITHUB_REPO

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

ensure_frontend_node_runtime() {
    if node_supports_vite; then
        echo "==> Node $(node --version) and npm $(npm --version) are ready"
        return
    fi

    for tool in curl tar sha256sum; do
        command -v "$tool" >/dev/null 2>&1 || die "Node.js bootstrap requires '$tool'."
    done
    log "Installing a supported Node.js LTS runtime locally for this build"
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

if [[ "$BUILD_LOCAL" == "1" || -n "$VERCEL_MODE" || "$BUILD_ANDROID" == "1" ]]; then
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
    if [[ "$BUILD_LOCAL" == "1" ]]; then
        printf '%s\n' "$(linux_asset LOCAL)" "$(windows_asset LOCAL)"
    fi
    if [[ "$BUILD_CLOUD" == "1" ]]; then
        printf '%s\n' "$(linux_asset CLOUD)" "$(windows_asset CLOUD)"
    fi
    return 0
}

validate_desktop_outputs() {
    local asset
    while IFS= read -r asset; do
        [[ -s "$asset" ]] || die "Desktop release artifact is missing or empty: $asset"
        case "$asset" in
            *.exe) file "$asset" | grep -qi 'PE32' || die "Invalid Windows artifact: $asset" ;;
            *) file "$asset" | grep -q 'ELF .* executable' || die "Invalid Linux artifact: $asset" ;;
        esac
    done < <(desktop_release_assets)
    log "Selected desktop artifacts passed file-type validation"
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
            "assets/index.html",
            "assets/config.js",
            "assets/licenses/COPYING.LGPLv2.1",
            "assets/licenses/FFmpeg-Media3-NOTICE.txt",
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

    if [[ "$BUILD_DESKTOP" == "1" ]]; then
        while IFS= read -r asset; do
            [[ -n "$asset" ]] && expected+=("${asset##*/}")
        done < <(desktop_release_assets)
    fi
    if [[ "$BUILD_ANDROID" == "1" ]]; then expected+=("StoreLimitless.apk"); fi

    names="$(gh release view "$GITHUB_RELEASE_TAG" --repo "$GITHUB_REPO" --json assets --jq '.assets[].name')"
    for name in "${expected[@]}"; do
        grep -Fqx -- "$name" <<< "$names" \
            || die "GitHub release verification failed: '$name' is not listed on '$GITHUB_RELEASE_TAG'."
    done
}

# Each worker publishes a run-specific readiness marker only after its artifact
# has been fully copied and validated. Never infer readiness from a stale file.
signal_release_ready() {
    if [[ -n "${STORELIMITLESS_READY_DIR:-}" ]]; then
        : > "$STORELIMITLESS_READY_DIR/${1##*/}.ready"
    fi
}

build_android_and_signal() {
    bash "$ANDROID_BUILDER" || return $?
    validate_android_output || return $?
    signal_release_ready "$APK_ASSET"
}

upload_one_asset() {
    local asset="$1"
    local name="${asset##*/}"
    local attempt
    [[ -s "$asset" ]] || { log "Missing completed artifact: $name"; return 1; }
    case "$asset" in
        "$APK_ASSET") ;; # APK was fully validated before the marker.
        *.exe) file "$asset" | grep -qi 'PE32' || return 1 ;;
        *) file "$asset" | grep -q 'ELF .* executable' || return 1 ;;
    esac
    for attempt in 1 2 3; do
        # Recheck write access before each attempt, regardless of visibility.
        if ! release_repo_writable; then
            log "Refusing upload of $name: GitHub write permission could not be verified"
            return 1
        fi
        log "Uploading $name (attempt $attempt/3) while other builds continue"
        if gh release upload "$GITHUB_RELEASE_TAG" "$asset" --repo "$GITHUB_REPO" --clobber; then
            log "Uploaded $name successfully"
            return 0
        fi
        log "Upload attempt $attempt failed for $name"
        if (( attempt < 3 )); then sleep "$((attempt * 2))"; fi
    done
    return 1
}

upload_ready_assets() {
    local -a assets=("$@")
    local -A started=() pids=()
    local asset pid
    local failures=0 running=0 finished=0
    while :; do
        # Reap uploads independently of build workers. The final wait on
        # each PID preserves its real exit status, including failed retries.
        for asset in "${!pids[@]}"; do
            pid="${pids[$asset]}"
            if ! kill -0 "$pid" 2>/dev/null; then
                if ! wait "$pid"; then
                    log "Upload failed after retries: ${asset##*/}"
                    failures=1
                fi
                unset 'pids[$asset]'
                running=$((running - 1))
            fi
        done
        # Start up to two uploads. Readiness comes from this invocation only.
        for asset in "${assets[@]}"; do
            (( running < 2 )) || break
            [[ -z "${started[$asset]:-}" ]] || continue
            [[ -f "$STORELIMITLESS_READY_DIR/${asset##*/}.ready" ]] || continue
            started["$asset"]=1
            upload_one_asset "$asset" &
            pids["$asset"]=$!
            running=$((running + 1))
        done
        if [[ -f "$STORELIMITLESS_READY_DIR/builds-finished" ]]; then
            # A failed build never emits a readiness marker. Drain successful
            # outputs anyway, then report missing artifacts and upload failures.
            finished=1
            for asset in "${assets[@]}"; do
                if [[ -z "${started[$asset]:-}" ]]; then
                    if [[ -f "$STORELIMITLESS_READY_DIR/${asset##*/}.ready" ]]; then
                        finished=0
                    else
                        log "Not uploaded (build did not finish): ${asset##*/}"
                        started["$asset"]=1
                        failures=1
                    fi
                fi
            done
            if (( finished == 1 && running == 0 )); then return "$failures"; fi
        fi
        sleep 0.5
    done
}


log "StoreLimitless unified release build"
printf 'Mode:    %s\n' "$MODE"
printf 'Version: %s\n' "$VERSION"
printf 'Release: %s\n' "$GITHUB_RELEASE_TAG"
printf 'Target:  %s\n' "$GITHUB_REPO"

# Set up the release once, before any producer can signal readiness.
UPLOAD_PID=""
STORELIMITLESS_READY_DIR=""
if [[ "$PUBLISH_RELEASE" == "1" ]]; then
    ensure_github_release
    STORELIMITLESS_READY_DIR="$(mktemp -d "$ROOT/build/release-ready.XXXXXX")"
    export STORELIMITLESS_READY_DIR
    RELEASE_ASSETS=()
    if [[ "$BUILD_DESKTOP" == "1" ]]; then
        mapfile -t RELEASE_ASSETS < <(desktop_release_assets)
    fi
    if [[ "$BUILD_ANDROID" == "1" ]]; then RELEASE_ASSETS+=("$APK_ASSET"); fi
    upload_ready_assets "${RELEASE_ASSETS[@]}" &
    UPLOAD_PID=$!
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
    DESKTOP_HOSTS="both"
    if [[ "$BUILD_LOCAL" == "1" && "$BUILD_CLOUD" == "0" ]]; then DESKTOP_HOSTS="local"; fi
    if [[ "$BUILD_LOCAL" == "0" && "$BUILD_CLOUD" == "1" ]]; then DESKTOP_HOSTS="cloud"; fi
    start_worker "Desktop Linux/Windows ($DESKTOP_HOSTS)" env STORELIMITLESS_DESKTOP_HOSTS="$DESKTOP_HOSTS" bash "$DESKTOP_BUILDER" 1 1
fi
if [[ -n "$VERCEL_MODE" ]]; then start_worker "Vercel frontend deployment" deploy_web_and_mark; fi
if [[ "$BUILD_ANDROID" == "1" ]]; then start_worker "Android APK build" build_android_and_signal; fi
if [[ "$BUILD_PROXY" == "1" ]]; then start_worker "Cloudflare CDN Worker deployment" deploy_proxy_and_mark; fi

BUILD_STATUS=0
wait_for_workers || BUILD_STATUS=$?

UPLOAD_STATUS=0
if [[ -n "$UPLOAD_PID" ]]; then
    : > "$STORELIMITLESS_READY_DIR/builds-finished"
    wait "$UPLOAD_PID" || UPLOAD_STATUS=$?
    rm -rf -- "$STORELIMITLESS_READY_DIR"
fi

if (( BUILD_STATUS != 0 || UPLOAD_STATUS != 0 )); then
    die "One or more build/upload stages failed. Successful artifacts may already have been published; check build/logs/build.log and build/logs/build-desktop.log."
fi

if [[ "$BUILD_DESKTOP" == "1" ]]; then
    validate_desktop_outputs
fi
if [[ "$BUILD_ANDROID" == "1" ]]; then validate_android_output; fi

if [[ "$PUBLISH_RELEASE" == "1" ]]; then
    verify_release_has_assets
elif [[ "$BUILD_DESKTOP" == "1" || "$BUILD_ANDROID" == "1" ]]; then
    log "Build artifacts retained locally; no GitHub release assets uploaded."
fi
# Record completion only after validation and selected release uploads succeed.
completed=()
if [[ "$BUILD_LOCAL" == "1" ]]; then completed+=(desktop-local); fi
if [[ "$BUILD_CLOUD" == "1" ]]; then completed+=(desktop-cloud); fi
if [[ "$BUILD_ANDROID" == "1" ]]; then completed+=(android); fi
if (( ${#completed[@]} )); then mark_targets "${completed[@]}"; fi

printf '\n\033[1;32m============================================================\033[0m\n'
printf '\033[1;32m StoreLimitless %s build completed\033[0m\n' "$MODE"
printf '\033[1;32m============================================================\033[0m\n'
if [[ "$PUBLISH_RELEASE" == "1" ]]; then
    printf 'GitHub release: https://github.com/%s/releases/tag/%s\n' "$GITHUB_REPO" "$GITHUB_RELEASE_TAG"
fi
if [[ "$BUILD_ANDROID" == "1" ]]; then printf 'Android APK:    %s\n' "$APK_ASSET"; else printf 'Android APK:    unchanged\n'; fi
if [[ "$BUILD_DESKTOP" == "1" ]]; then
    printf 'Desktop assets:\n'
    desktop_release_assets | sed 's/^/  /'
else
    printf 'Desktop assets: unchanged\n'
fi
printf 'Log:            %s\n' "$LOG_FILE"
