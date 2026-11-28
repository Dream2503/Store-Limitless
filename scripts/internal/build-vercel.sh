#!/usr/bin/env bash
# Build and deploy both StoreLimitless Vercel applications:
#   store-limitless-frontend -> React/Vite frontend
#   store-limitless          -> Next.js API proxy

set -Eeuo pipefail

SYSTEM_PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
PATH="${PATH:+${PATH}:}${SYSTEM_PATH}"
export PATH

log() {
    printf '\n\033[1;32m==> %s\033[0m\n' "$1"
}

fail() {
    printf 'Error: %s\n' "$1" >&2
    exit 1
}

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${VERSION:-0.1.0}"
[[ "$VERSION" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]] || fail "Invalid VERSION '$VERSION'."
GITHUB_RELEASE_TAG="${GITHUB_RELEASE_TAG:-v$VERSION}"

DEPLOY_MODE="all"
REPO_PATH=""
case "${1:-}" in
    frontend|backend|all)
        DEPLOY_MODE="$1"
        REPO_PATH="${2:-}"
        ;;
    "")
        ;;
    *)
        REPO_PATH="$1"
        if [[ "${2:-}" == "frontend" || "${2:-}" == "backend" || "${2:-}" == "all" ]]; then
            DEPLOY_MODE="$2"
        elif [[ -n "${2:-}" ]]; then
            fail "This internal Vercel worker is invoked by ./build.sh; use ./build.sh frontend or ./build.sh backend."
        fi
        ;;
esac

if [[ -n "$REPO_PATH" ]]; then
    REPO_ROOT="$(cd -- "$REPO_PATH" && pwd)"
elif [[ -f "$SCRIPT_DIR/frontend/package.json" ]]; then
    REPO_ROOT="$SCRIPT_DIR"
elif [[ -f "$PWD/frontend/package.json" ]]; then
    REPO_ROOT="$(cd -- "$PWD" && pwd)"
else
    cat >&2 <<'MESSAGE'
Could not find the StoreLimitless repository (expected frontend/package.json).
This internal Vercel worker is invoked by ./build.sh from the repository checkout.
MESSAGE
    exit 1
fi

FRONTEND_DIR="$REPO_ROOT/frontend"
BACKEND_DIR="$REPO_ROOT/backend/storelimitlessbackend"

# npm normalizes NPM_CONFIG_CACHE_DIR to the invalid config key "cache-dir".
# Remove it from this shell and any local npmrc files before invoking npm.
unset NPM_CONFIG_CACHE_DIR npm_config_cache_dir
for npmrc in "$HOME/.npmrc" "$REPO_ROOT/.npmrc" "$FRONTEND_DIR/.npmrc" "$BACKEND_DIR/.npmrc"; do
    if [[ -f "$npmrc" ]]; then
        sed -i -E '/^[[:space:]]*cache-dir[[:space:]]*=/Id' "$npmrc"
    fi
done

if [[ "$DEPLOY_MODE" != "frontend" ]]; then
    fail "The Vercel API proxy is retired; run ./build.sh proxy for Cloudflare Workers."
fi

FRONTEND_VERCEL_DIR="$FRONTEND_DIR/.vercel"
BACKEND_VERCEL_DIR="$BACKEND_DIR/.vercel"
FRONTEND_PROJECT_JSON="$FRONTEND_VERCEL_DIR/project.json"
BACKEND_PROJECT_JSON="$BACKEND_VERCEL_DIR/project.json"
FRONTEND_ENV_FILE="$REPO_ROOT/build/vercel-env/frontend.env"
BACKEND_ENV_FILE="$REPO_ROOT/build/vercel-env/backend.env"
FRONTEND_DOMAIN="${VERCEL_FRONTEND_DOMAIN:-storelimitless.vercel.app}"
BACKEND_DOMAIN="cdn.storelimitless.workers.dev"
BACKEND_API_URL="https://${BACKEND_DOMAIN}"
FRONTEND_PROJECT="${VERCEL_FRONTEND_PROJECT:-store-limitless-frontend}"
BACKEND_PROJECT="${VERCEL_BACKEND_PROJECT:-store-limitless}"
VERCEL_SCOPE="${VERCEL_SCOPE:-store-limitless1}"
EXPECTED_VERCEL_USER="${VERCEL_EXPECTED_USER:-}"
GITHUB_RELEASE_TAG="${GITHUB_RELEASE_TAG:-v$VERSION}"
RELEASE_ROOT="$REPO_ROOT/releases"
LINUX_RELEASE_DIR="$RELEASE_ROOT/linux"
WINDOWS_RELEASE_DIR="$RELEASE_ROOT/windows"

VERCEL_IGNORE_FILE="$REPO_ROOT/.vercelignore"
VERCEL_IGNORE_BACKUP=""
VERCEL_IGNORE_EXISTED=0
VERCEL_IGNORE_SAVED=0

save_original_vercelignore() {
    [[ "$VERCEL_IGNORE_SAVED" == "1" ]] && return 0

    if [[ -f "$VERCEL_IGNORE_FILE" ]]; then
        VERCEL_IGNORE_BACKUP="$(mktemp "$REPO_ROOT/.vercelignore.backup.XXXXXX")"
        cp -p "$VERCEL_IGNORE_FILE" "$VERCEL_IGNORE_BACKUP"
        VERCEL_IGNORE_EXISTED=1
    fi
    VERCEL_IGNORE_SAVED=1
}

restore_vercelignore() {
    [[ "$VERCEL_IGNORE_SAVED" == "1" ]] || return 0

    if [[ "$VERCEL_IGNORE_EXISTED" == "1" ]]; then
        cp -p "$VERCEL_IGNORE_BACKUP" "$VERCEL_IGNORE_FILE"
        rm -f "$VERCEL_IGNORE_BACKUP"
    else
        rm -f "$VERCEL_IGNORE_FILE"
    fi

    VERCEL_IGNORE_BACKUP=""
    VERCEL_IGNORE_EXISTED=0
    VERCEL_IGNORE_SAVED=0
}

write_api_vercelignore() {
    save_original_vercelignore
    cat > "$VERCEL_IGNORE_FILE" <<'IGNORE'
# Exclude local build output and dependency trees from the monorepo upload.
# Keep backend/storelimitlessbackend intact so Vercel can resolve its Root Directory.
/.git/
/build/
# Local Gradle/Chaquopy caches contain environment symlinks and are not
# source files; Vercel must not traverse or archive this workspace.
/.android-build/
/releases/
/data/
/android/
/core/utils/env.py
/Store-Limitless-api/
**/.env*
.vercel-context-backup.*
.vercelignore.backup.*
**/node_modules/
**/.next/
**/dist/
**/target/
**/__pycache__/
**/.pytest_cache/
**/.mypy_cache/
**/.ruff_cache/
**/.venv/
**/venv/
**/*.pyc
**/*.log
IGNORE
}

write_frontend_vercelignore() {
    # Use the same exclusion-only filter. Preserve frontend/ so Vercel can
    # resolve the configured Root Directory and run its source build.
    write_api_vercelignore
}

trap restore_vercelignore EXIT


release_asset_paths() {
    printf '%s\n' \
        "$LINUX_RELEASE_DIR/StoreLimitlessServer.LOCAL._$VERSION" \
        "$LINUX_RELEASE_DIR/StoreLimitlessServer.CLOUD._$VERSION" \
        "$WINDOWS_RELEASE_DIR/StoreLimitlessServer.LOCAL_$VERSION.exe" \
        "$WINDOWS_RELEASE_DIR/StoreLimitlessServer.CLOUD._$VERSION.exe"
}

validate_release_assets() {
    local asset
    local count=0

    command -v gh >/dev/null 2>&1 || fail "GitHub CLI (gh) is required. Install it and run 'gh auth login'."
    gh auth status >/dev/null 2>&1 || fail "GitHub CLI is not authenticated. Run 'gh auth login' with access to Dream2503/Store-Limitless."

    while IFS= read -r asset; do
        [[ -n "$asset" ]] || continue
        [[ -f "$asset" ]] || fail "Missing release asset: $asset. Run ./build.sh to build all four desktop executables first."
        [[ -s "$asset" ]] || fail "Release asset is empty: $asset"
        count=$((count + 1))
    done < <(release_asset_paths)

    [[ "$count" -eq 4 ]] || fail "Expected exactly four release assets; found $count."
}

upload_release_assets() {
    local asset
    local -a assets=()

    validate_release_assets
    while IFS= read -r asset; do
        [[ -n "$asset" ]] && assets+=("$asset")
    done < <(release_asset_paths)

    log "Uploading four executables to GitHub release '$GITHUB_RELEASE_TAG'"
    gh release upload "$GITHUB_RELEASE_TAG" "${assets[@]}" --repo Dream2503/Store-Limitless --clobber
    for asset in "${assets[@]}"; do
        printf '  Uploaded: %s\n' "${asset##*/}"
    done
}



if [[ "$DEPLOY_MODE" != "backend" ]]; then
    [[ -f "$FRONTEND_DIR/package.json" ]] || fail "frontend/package.json was not found under $REPO_ROOT"
    [[ -f "$FRONTEND_DIR/package-lock.json" ]] || fail "frontend/package-lock.json is required for a reproducible frontend install"
    [[ -f "$FRONTEND_DIR/vercel.json" ]] || fail "frontend/vercel.json was not found; expected the StoreLimitless Vite frontend"
fi
if [[ "$DEPLOY_MODE" != "frontend" ]]; then
    [[ -f "$BACKEND_DIR/package.json" ]] || fail "backend/storelimitlessbackend/package.json was not found"
    [[ -f "$BACKEND_DIR/package-lock.json" ]] || fail "backend/storelimitlessbackend/package-lock.json is required for a reproducible API proxy install"
    [[ -f "$BACKEND_DIR/vercel.json" ]] || fail "backend/storelimitlessbackend/vercel.json was not found"
fi
if [[ "$DEPLOY_MODE" == "all" ]]; then
    validate_release_assets
fi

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
        log "Node $(node --version) and npm $(npm --version) are ready"
        return
    fi

    log "Installing a supported Node.js LTS runtime for Vercel"
    for tool in curl tar sha256sum; do
        command -v "$tool" >/dev/null 2>&1 || fail "Node.js bootstrap requires '$tool'."
    done

    local node_version="${NODE_RUNTIME_VERSION:-}"
    local node_arch archive_name archive_path expected_sha
    local node_dir="$REPO_ROOT/build/node-runtime-vercel"
    mkdir -p "$REPO_ROOT/build"

    if [[ -z "$node_version" && -x "$node_dir/bin/node" && -x "$node_dir/bin/npm" ]]; then
        local previous_path="$PATH"
        export PATH="$node_dir/bin:$PATH"
        if node_supports_vite; then
            log "Reusing cached Node $(node --version) and npm $(npm --version)"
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
    [[ -n "$node_version" ]] || fail "Could not determine a supported Node.js LTS release. Set NODE_RUNTIME_VERSION explicitly."
    [[ "$node_version" == v* ]] || node_version="v$node_version"
    [[ "$node_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "Invalid NODE_RUNTIME_VERSION '$node_version'."

    case "$(uname -m)" in
        x86_64|amd64) node_arch="x64" ;;
        aarch64|arm64) node_arch="arm64" ;;
        *) fail "Automatic Node.js installation does not support architecture $(uname -m)." ;;
    esac

    archive_name="node-${node_version}-linux-${node_arch}.tar.xz"
    archive_path="$REPO_ROOT/build/$archive_name"
    if [[ ! -s "$archive_path" ]]; then
        curl -fsSL --retry 3 "https://nodejs.org/dist/${node_version}/${archive_name}" -o "$archive_path" \
            || fail "Could not download Node.js ${node_version}."
    fi
    expected_sha="$(curl -fsSL --retry 3 "https://nodejs.org/dist/${node_version}/SHASUMS256.txt" | awk -v filename="$archive_name" '$2 == filename {print $1; exit}')"
    [[ "$expected_sha" =~ ^[a-fA-F0-9]{64}$ ]] || fail "Could not obtain the official Node.js SHA-256 checksum."
    printf '%s  %s\n' "$expected_sha" "$archive_path" | sha256sum -c - \
        || fail "Node.js archive checksum validation failed."

    # Preserve the existing cached runtime directory; overlay the verified
    # versioned archive rather than purging the toolchain folder.
    mkdir -p "$node_dir"
    tar -xJf "$archive_path" -C "$node_dir" --strip-components=1
    export PATH="$node_dir/bin:$PATH"
    node_supports_vite || fail "Downloaded Node.js is not compatible with the installed frontend toolchain."
    log "Using Node $(node --version) and npm $(npm --version)"
}

command -v git >/dev/null 2>&1 || fail "Required tool 'git' is not installed or not on PATH."
ensure_node_runtime

# Use the installed CLI when available, otherwise use npx to get the Vercel CLI.
vercel_cli() {
    if command -v vercel >/dev/null 2>&1; then
        vercel "$@"
    else
        npx --yes vercel@latest "$@"
    fi
}

run_vercel_in() {
    local working_dir="$1"
    shift
    (cd "$working_dir" && vercel_cli "$@")
}

remove_invalid_npm_cache_env() {
    local working_dir="$1"
    local label="$2"
    local environment variable env_list
    local -a scope_args=()
    [[ -n "$VERCEL_SCOPE" ]] && scope_args+=(--scope "$VERCEL_SCOPE")

    # The warning in the Vercel build log comes from an environment variable
    # named NPM_CONFIG_CACHE_DIR. It is not a valid npm option. Remove only
    # that obsolete variable, if present, from this project's environments.
    for variable in NPM_CONFIG_CACHE_DIR npm_config_cache_dir; do
        for environment in production preview development; do
            if env_list="$(run_vercel_in "$working_dir" env ls "$environment" "${scope_args[@]}" 2>/dev/null)"; then
                if grep -Fqi "$variable" <<< "$env_list"; then
                    log "Removing obsolete $variable from $label ($environment)"
                    run_vercel_in "$working_dir" env rm "$variable" "$environment" --yes "${scope_args[@]}"
                fi
            fi
        done
    done
}


# Vercel's Root Directory setting is repository-relative. Running build/deploy
# from inside that configured subdirectory makes the CLI append it twice.
# Expose the selected app's .vercel context at the monorepo root temporarily,
# then invoke the CLI from the repository root so Root Directory resolves once.
restore_orphaned_root_vercel() {
    local candidate
    local -a candidates=()

    [[ -e "$REPO_ROOT/.vercel" || -L "$REPO_ROOT/.vercel" ]] && return 0

    shopt -s nullglob
    candidates=("$REPO_ROOT"/.vercel-context-backup.*)
    shopt -u nullglob

    for candidate in "${candidates[@]}"; do
        if [[ -e "$candidate/original" || -L "$candidate/original" ]]; then
            mv "$candidate/original" "$REPO_ROOT/.vercel" || fail "Could not restore the previous repository-root .vercel directory from $candidate."
            rmdir "$candidate" 2>/dev/null || true
            log "Restored previous repository-root Vercel context"
            return 0
        fi
        # Remove an empty leftover backup directory, but never delete contents.
        rmdir "$candidate" 2>/dev/null || true
    done
}

run_vercel_from_repo_root() {
    local project_dir="$1"
    shift

    local root_vercel_dir="$REPO_ROOT/.vercel"
    local backup_dir=""
    local status=0

    [[ -d "$project_dir/.vercel" ]] || fail "Missing Vercel project context: $project_dir/.vercel"

    restore_orphaned_root_vercel

    if [[ -e "$root_vercel_dir" || -L "$root_vercel_dir" ]]; then
        backup_dir="$(mktemp -d "${TMPDIR:-/tmp}/storelimitless-vercel-context.XXXXXX")"
        mv "$root_vercel_dir" "$backup_dir/original"
    fi

    if ! ln -s "$project_dir/.vercel" "$root_vercel_dir"; then
        if [[ -n "$backup_dir" ]]; then
            mv "$backup_dir/original" "$root_vercel_dir"
            rmdir "$backup_dir"
        fi
        fail "Could not prepare the Vercel project context at the repository root."
    fi

    if (cd "$REPO_ROOT" && vercel_cli "$@"); then
        status=0
    else
        status=$?
    fi

    rm -f "$root_vercel_dir"
    if [[ -n "$backup_dir" ]]; then
        mv "$backup_dir/original" "$root_vercel_dir"
        rm -rf -- "$backup_dir"
    fi

    return "$status"
}

project_name_from_link() {
    local project_json="$1"
    [[ -f "$project_json" ]] || return 0
    node -e 'try { process.stdout.write(String(JSON.parse(require("fs").readFileSync(process.argv[1], "utf8")).projectName || "")); } catch {}' "$project_json"
}

project_id_from_link() {
    local project_json="$1"
    [[ -f "$project_json" ]] || return 0
    node -e 'try { process.stdout.write(String(JSON.parse(require("fs").readFileSync(process.argv[1], "utf8")).projectId || "")); } catch {}' "$project_json"
}

ensure_project_link() {
    local working_dir="$1"
    local project_json="$2"
    local project_name="$3"
    local label="$4"
    local inspect_args=(project inspect "$project_name")
    local create_args=(project create "$project_name")
    local link_args=(link --yes --project "$project_name")

    if [[ -n "$VERCEL_SCOPE" ]]; then
        inspect_args+=(--scope "$VERCEL_SCOPE")
        create_args+=(--scope "$VERCEL_SCOPE")
        link_args+=(--scope "$VERCEL_SCOPE")
    fi

    log "Verifying the $label Vercel project '$project_name'"
    if ! run_vercel_in "$working_dir" "${inspect_args[@]}" >/dev/null 2>&1; then
        log "Project '$project_name' was not found in the selected Vercel scope; creating it"
        if ! run_vercel_in "$working_dir" "${create_args[@]}"; then
            fail "Could not create Vercel project '$project_name'. Check the project name, scope, and account permissions. You can override it with the corresponding VERCEL_*_PROJECT variable."
        fi
    fi

    # Each app has its own .vercel/project.json. Never share a link context
    # between the frontend and API proxy in this monorepo.
    log "Linking the $label directory to '$project_name'"
    run_vercel_in "$working_dir" "${link_args[@]}"

    local linked_name linked_id
    linked_name="$(project_name_from_link "$project_json")"
    linked_id="$(project_id_from_link "$project_json")"
    [[ "${linked_name,,}" == "${project_name,,}" ]] || fail "$label directory is linked to '$linked_name', not '$project_name'; refusing to deploy the wrong project."
    [[ -n "$linked_id" ]] || fail "Vercel did not write a projectId to $project_json; refusing to deploy."
    printf '%s project: %s (project ID %s)\n' "$label" "$project_name" "$linked_id"
}

pull_production_environment() {
    local working_dir="$1"
    local env_file="$2"
    local label="$3"
    mkdir -p "$(dirname -- "$env_file")"
    local env_pull_args=(env pull "$env_file" --environment=production --yes)
    if [[ -n "$VERCEL_SCOPE" ]]; then env_pull_args+=(--scope "$VERCEL_SCOPE"); fi

    log "Pulling $label production environment variables"
    run_vercel_in "$working_dir" "${env_pull_args[@]}"
    chmod 600 "$env_file" 2>/dev/null || true
}

extract_deployment_url() {
    local deployment_output="$1"
    printf '%s\n' "$deployment_output" \
        | grep -Eo 'https://[A-Za-z0-9.-]+\.vercel\.app' \
        | grep -Fvx "https://${FRONTEND_DOMAIN}" \
        | grep -Fvx "https://${BACKEND_DOMAIN}" \
        | tail -n 1 || true
}

DEPLOYMENT_URL_RESULT=""
deploy_project() {
    local working_dir="$1"
    local project_name="$2"
    local label="$3"
    local deployment_mode="$4"
    local deploy_args=(deploy --prod --yes)
    local deployment_output deployment_url

    case "$deployment_mode" in
        source)
            # Archive the monorepo upload as one .tgz to stay below Vercel's
            # 15,000 individual-file upload limit.
            # The production build still runs remotely with encrypted env vars.
            deploy_args+=(--archive=tgz)
            ;;
        prebuilt)
            deploy_args+=(--prebuilt)
            ;;
        *)
            fail "Unsupported deployment mode '$deployment_mode' for $label."
            ;;
    esac

    if [[ -n "$VERCEL_SCOPE" ]]; then deploy_args+=(--scope "$VERCEL_SCOPE"); fi

    log "Deploying the $label project '$project_name' ($deployment_mode)"
    if ! deployment_output="$(run_vercel_from_repo_root "$working_dir" "${deploy_args[@]}" 2>&1)"; then
        printf '%s\n' "$deployment_output" >&2
        fail "$label deployment failed. The other project and GitHub release upload will be skipped."
    fi
    printf '%s\n' "$deployment_output"

    deployment_url="$(extract_deployment_url "$deployment_output")"
    [[ -n "$deployment_url" ]] || fail "Could not extract the $label deployment URL from Vercel CLI output."
    DEPLOYMENT_URL_RESULT="$deployment_url"
}

log "Checking tools and Vercel authentication"
printf 'Node: %s\n' "$(node --version)"
printf 'npm:  %s\n' "$(npm --version)"
if ! vercel_cli whoami >/dev/null 2>&1; then
    echo "You are not logged into Vercel. Starting Vercel login..."
    vercel_cli login
fi

AUTHENTICATED_USER="$(vercel_cli whoami 2>/dev/null | tr -d '\r' | tail -n 1)"
[[ -n "$AUTHENTICATED_USER" ]] || fail "Could not determine the authenticated Vercel user."
printf 'Vercel account: %s\n' "$AUTHENTICATED_USER"

if [[ -n "$EXPECTED_VERCEL_USER" && "${AUTHENTICATED_USER,,}" != "${EXPECTED_VERCEL_USER,,}" ]]; then
    fail "Authenticated as '$AUTHENTICATED_USER', but VERCEL_EXPECTED_USER is '$EXPECTED_VERCEL_USER'. Run 'vercel logout' then 'vercel login' with the intended account."
fi

if [[ -n "$VERCEL_SCOPE" ]]; then
    printf 'Vercel deployment scope: %s\n' "$VERCEL_SCOPE"
else
    printf 'Vercel deployment scope: personal scope for %s\n' "$AUTHENTICATED_USER"
fi

# Keep per-project Vercel links and pulled production env files out of Git.
if git -C "$REPO_ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    GIT_EXCLUDE="$(git -C "$REPO_ROOT" rev-parse --git-path info/exclude)"
    if [[ "$GIT_EXCLUDE" != /* ]]; then GIT_EXCLUDE="$REPO_ROOT/$GIT_EXCLUDE"; fi
    mkdir -p "$(dirname -- "$GIT_EXCLUDE")"
    touch "$GIT_EXCLUDE"
    for exclude_pattern in \
        '/frontend/.vercel/' \
        '/backend/storelimitlessbackend/.vercel/' \
        '/frontend/.env.production.local' \
        '/backend/storelimitlessbackend/.env.production.local'; do
        if ! grep -Fqx "$exclude_pattern" "$GIT_EXCLUDE"; then
            printf '%s\n' "$exclude_pattern" >> "$GIT_EXCLUDE"
        fi
    done
fi

# Link only the projects selected for this deployment. Each app keeps its own
# Vercel context so the CLI cannot accidentally deploy using the other app's ID.
if [[ "$DEPLOY_MODE" != "frontend" ]]; then
    ensure_project_link "$BACKEND_DIR" "$BACKEND_PROJECT_JSON" "$BACKEND_PROJECT" "API proxy"
fi
if [[ "$DEPLOY_MODE" != "backend" ]]; then
    ensure_project_link "$FRONTEND_DIR" "$FRONTEND_PROJECT_JSON" "$FRONTEND_PROJECT" "frontend"
fi


# Remove the invalid npm setting from linked Vercel environments as well as
# the local shell; otherwise remote builds can keep printing the same warning.
if [[ "$DEPLOY_MODE" != "frontend" ]]; then
    remove_invalid_npm_cache_env "$BACKEND_DIR" "API proxy"
fi
if [[ "$DEPLOY_MODE" != "backend" ]]; then
    remove_invalid_npm_cache_env "$FRONTEND_DIR" "frontend"
    if [[ "${STORELIMITLESS_FRONTEND_DEPS_READY:-0}" != "1" ]]; then
        log "Updating frontend dependencies in place; preserving node_modules"
        (cd "$FRONTEND_DIR" && npm install --prefer-offline --no-audit --no-fund)
    else
        log "Reusing the frontend dependencies prepared by ./build.sh"
    fi
    pull_production_environment "$FRONTEND_DIR" "$FRONTEND_ENV_FILE" "frontend"
    VERCEL_FRONTEND_DIST="$REPO_ROOT/build/vercel-frontend-dist"
    VERCEL_FRONTEND_MARKER="$REPO_ROOT/build/vercel-frontend.sha256"
    VERCEL_FRONTEND_FINGERPRINT="$(
        {
            find "$FRONTEND_DIR" \
                \( -path "$FRONTEND_DIR/node_modules" -o -path "$FRONTEND_DIR/dist" \
                   -o -path "$FRONTEND_DIR/.git" -o -path "$FRONTEND_DIR/.vercel" \
                   -o -path "$FRONTEND_DIR/coverage" -o -path "$FRONTEND_DIR/.cache" \) -prune -o \
                -type f ! -name '.env*' ! -name '*.log' ! -name '*.pyc' ! -name '*.pyo' -print0 \
                | sort -z | xargs -0 -r sha256sum
            sha256sum "$FRONTEND_ENV_FILE"
            printf '%s\n' "$BACKEND_API_URL"
        } | sha256sum | awk '{print $1}'
    )"
    if [[ -f "$VERCEL_FRONTEND_MARKER" \
        && "$(cat "$VERCEL_FRONTEND_MARKER")" == "$VERCEL_FRONTEND_FINGERPRINT" \
        && -s "$VERCEL_FRONTEND_DIST/index.html" ]]; then
        log "Reusing unchanged cached Vercel frontend output"
    else
        log "Building the Vite frontend because its source or production environment changed"
        (cd "$FRONTEND_DIR" && VITE_API_URL="$BACKEND_API_URL" npm run build -- --outDir "$VERCEL_FRONTEND_DIST")
        [[ -s "$VERCEL_FRONTEND_DIST/index.html" ]] || fail "The Vercel frontend build did not produce index.html."
        printf '%s\n' "$VERCEL_FRONTEND_FINGERPRINT" > "$VERCEL_FRONTEND_MARKER"
    fi
fi
if [[ "$DEPLOY_MODE" != "frontend" ]]; then
    pull_production_environment "$BACKEND_DIR" "$BACKEND_ENV_FILE" "API proxy"
    require_backend_env_value() {
        local variable_name="$1"
        if ! grep -Eq "^${variable_name}=.+$" "$BACKEND_ENV_FILE"; then
            fail "The API proxy production environment is missing $variable_name. Add it to the '$BACKEND_PROJECT' Vercel project's Production environment, then rerun this script."
        fi
    }
    require_backend_env_value "UPSTASH_REDIS_REST_URL"
    require_backend_env_value "UPSTASH_REDIS_REST_TOKEN"
    require_backend_env_value "STORELIMITLESS_PROXY_TOKEN"
fi


# Deploy only the Vercel project selected by the caller.
if [[ "$DEPLOY_MODE" != "frontend" ]]; then
    write_api_vercelignore
    log "API upload excludes local data, releases, dependency trees, and build caches"
    deploy_project "$BACKEND_DIR" "$BACKEND_PROJECT" "API proxy" "source"
    BACKEND_DEPLOYMENT_URL="$DEPLOYMENT_URL_RESULT"
    # Confirm the public production alias serves this routing generation,
    # not an older deployment. This works even if Colab is stopped.
    log "Verifying WebDAV-capable API proxy at $BACKEND_API_URL"
    python3 - "$BACKEND_API_URL" <<'PY'
import json
import sys
import time
from urllib.request import Request, urlopen
from urllib.error import URLError

url = sys.argv[1].rstrip("/") + "/health"
for attempt in range(6):
    try:
        with urlopen(Request(url, headers={"Cache-Control": "no-cache"}), timeout=5) as reply:
            if json.load(reply).get("webdavProxy") == 1:
                print("Production proxy routing generation verified.")
                break
    except (URLError, OSError, ValueError):
        pass
    if attempt < 5:
        time.sleep(2)
else:
    raise SystemExit("Production alias does not report the WebDAV proxy generation. Check Vercel project/domain assignment.")
PY
fi
if [[ "$DEPLOY_MODE" != "backend" ]]; then
    write_frontend_vercelignore
    log "Frontend source upload excludes local data, releases, dependency trees, and build caches"
    deploy_project "$FRONTEND_DIR" "$FRONTEND_PROJECT" "frontend" "source"
    FRONTEND_DEPLOYMENT_URL="$DEPLOYMENT_URL_RESULT"
fi

# Restore the user/repository .vercelignore before leaving the deployment flow.
restore_vercelignore

# Standalone all mode retains its legacy release behavior. The public unified
# ./build.sh invokes this worker only in frontend/backend modes and publishes
# the release assets after the Android build succeeds.
if [[ "$DEPLOY_MODE" == "frontend" ]]; then
    cat <<MESSAGE

StoreLimitless frontend deployment completed:
  Frontend: https://${FRONTEND_DOMAIN} ($FRONTEND_PROJECT)

The API proxy was not deployed and no GitHub release assets were uploaded.
No git commit or git push was performed.
MESSAGE
elif [[ "$DEPLOY_MODE" == "backend" ]]; then
    cat <<MESSAGE

StoreLimitless API proxy deployment completed:
  API proxy: https://${BACKEND_DOMAIN} ($BACKEND_PROJECT)

The frontend was not deployed and no GitHub release assets were uploaded.
No git commit or git push was performed.
MESSAGE
else
    upload_release_assets

    cat <<MESSAGE

Both StoreLimitless Vercel deployments completed:
  Frontend:  https://${FRONTEND_DOMAIN}  ($FRONTEND_PROJECT)
  API proxy: https://${BACKEND_DOMAIN}  ($BACKEND_PROJECT)

The API proxy was deployed first, followed by the frontend.
GitHub release: https://github.com/Dream2503/Store-Limitless/releases/tag/$GITHUB_RELEASE_TAG
Uploaded: four Linux/Windows LOCAL/CLOUD executables.
No git commit or git push was performed.
MESSAGE
fi
