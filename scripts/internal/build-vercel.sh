#!/usr/bin/env bash
# Deploy only the StoreLimitless Vite frontend.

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

DEPLOY_MODE="frontend"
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

# npm normalizes NPM_CONFIG_CACHE_DIR to the invalid config key "cache-dir".
# Remove it from this shell and any local npmrc files before invoking npm.
unset NPM_CONFIG_CACHE_DIR npm_config_cache_dir
for npmrc in "$HOME/.npmrc" "$REPO_ROOT/.npmrc" "$FRONTEND_DIR/.npmrc"; do
    if [[ -f "$npmrc" ]]; then
        sed -i -E '/^[[:space:]]*cache-dir[[:space:]]*=/Id' "$npmrc"
    fi
done

if [[ "$DEPLOY_MODE" != "frontend" ]]; then
    fail "The Vercel API proxy is retired; run ./build.sh proxy for Cloudflare Workers."
fi

FRONTEND_VERCEL_DIR="$FRONTEND_DIR/.vercel"
FRONTEND_PROJECT_JSON="$FRONTEND_VERCEL_DIR/project.json"
FRONTEND_ENV_FILE="$REPO_ROOT/build/vercel-env/frontend.env"
FRONTEND_DOMAIN="${VERCEL_FRONTEND_DOMAIN:-storelimitless.vercel.app}"
BACKEND_DOMAIN="cdn.storelimitless.workers.dev"
BACKEND_API_URL="https://${BACKEND_DOMAIN}"
FRONTEND_PROJECT="${VERCEL_FRONTEND_PROJECT:-store-limitless-frontend}"
VERCEL_SCOPE="${VERCEL_SCOPE:-store-limitless1}"
EXPECTED_VERCEL_USER="${VERCEL_EXPECTED_USER:-}"

VERCEL_STATE_DIR="$REPO_ROOT/build/vercel"
mkdir -p "$VERCEL_STATE_DIR"
VERCEL_IGNORE_FILE="$REPO_ROOT/.vercelignore"
VERCEL_IGNORE_BACKUP=""
VERCEL_IGNORE_EXISTED=0
VERCEL_IGNORE_SAVED=0

save_original_vercelignore() {
    [[ "$VERCEL_IGNORE_SAVED" == "1" ]] && return 0

    if [[ -f "$VERCEL_IGNORE_FILE" ]]; then
        VERCEL_IGNORE_BACKUP="$(mktemp "$VERCEL_STATE_DIR/vercelignore.backup.XXXXXX")"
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
# Keep frontend/ intact for Vercel's Root Directory.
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
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP


[[ -f "$FRONTEND_DIR/package.json" && -f "$FRONTEND_DIR/package-lock.json" && -f "$FRONTEND_DIR/vercel.json" ]] || fail "Incomplete Vite frontend source."
for tool in git node npm python3; do
    command -v "$tool" >/dev/null 2>&1 || fail "Missing $tool; invoke this worker through ./build.sh."
done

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
    candidates=("$VERCEL_STATE_DIR"/context-backup.* "$REPO_ROOT"/.vercel-context-backup.*)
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
        backup_dir="$(mktemp -d "$VERCEL_STATE_DIR/context-backup.XXXXXX")"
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

# App Links must match the key already used by the APK. Only its public
# certificate digest is sent to Vercel; never generate or replace a key here.
resolve_app_link_fingerprint() {
    local keytool_bin="" keystore candidate digest
    if [[ -n "${STORELIMITLESS_APP_LINK_SHA256:-}" ]]; then
        digest="${STORELIMITLESS_APP_LINK_SHA256^^}"
    else
        keystore="${ANDROID_USER_HOME:-${ANDROID_SDK_HOME:+$ANDROID_SDK_HOME/.android}}"
        keystore="${keystore:-$HOME/.android}/debug.keystore"
        [[ -s "$keystore" ]] || fail "Android signing keystore not found. Build the APK first with ./build.sh android, then run ./build.sh web, or set STORELIMITLESS_APP_LINK_SHA256 to the actual APK signer fingerprint."
        for candidate in "${JAVA_HOME:-}/bin/keytool" "$(command -v keytool || true)" /usr/lib/jvm/*/bin/keytool; do
            if [[ -x "$candidate" ]]; then keytool_bin="$candidate"; break; fi
        done
        [[ -n "$keytool_bin" ]] || fail "Cannot read Android signing certificate: keytool not found. Set JAVA_HOME or STORELIMITLESS_APP_LINK_SHA256."
        digest="$("$keytool_bin" -exportcert -alias androiddebugkey -keystore "$keystore" -storepass android | sha256sum | awk '{print toupper($1)}' | sed 's/../&:/g; s/:$//')" || fail "Could not export the APK signing certificate."
    fi
    [[ "$digest" =~ ^([0-9A-F]{2}:){31}[0-9A-F]{2}$ ]] || fail "Invalid Android signing certificate SHA-256 fingerprint."
    export STORELIMITLESS_APP_LINK_SHA256="$digest"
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
            deploy_args+=(--archive=tgz --build-env "STORELIMITLESS_APP_LINK_SHA256=$STORELIMITLESS_APP_LINK_SHA256")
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
        if grep -Fq "TEAM_ACCESS_REQUIRED" <<< "$deployment_output"; then
            printf '%s\n' \
                'Vercel rejected the Git commit author, not the frontend build.' \
                'Check https://vercel.com/account/settings/authentication and connect the GitHub account that actually authored the commit.' \
                'Verify team/project access and the author email; do not impersonate another author.' \
                'After correcting authorization, retry with ./build.sh web.' >&2
        fi
        fail "$label deployment failed. Completed binary artifacts remain in build/releases/; permitted progressive uploads may already have finished."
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
        '/frontend/.env.production.local'; do
        if ! grep -Fqx "$exclude_pattern" "$GIT_EXCLUDE"; then
            printf '%s\n' "$exclude_pattern" >> "$GIT_EXCLUDE"
        fi
    done
fi

resolve_app_link_fingerprint
ensure_project_link "$FRONTEND_DIR" "$FRONTEND_PROJECT_JSON" "$FRONTEND_PROJECT" "frontend"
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
            printf '%s\n' "$BACKEND_API_URL" "$STORELIMITLESS_APP_LINK_SHA256"
        } | sha256sum | awk '{print $1}'
    )"
    if [[ -f "$VERCEL_FRONTEND_MARKER" \
        && "$(cat "$VERCEL_FRONTEND_MARKER")" == "$VERCEL_FRONTEND_FINGERPRINT" \
        && -s "$VERCEL_FRONTEND_DIST/index.html" ]]; then
        log "Reusing unchanged cached Vercel frontend output"
    else
        log "Building the Vite frontend because its source or production environment changed"
        (cd "$FRONTEND_DIR" && VITE_API_URL="$BACKEND_API_URL" npm run build -- --outDir "$VERCEL_FRONTEND_DIST" --emptyOutDir)
        [[ -s "$VERCEL_FRONTEND_DIST/index.html" ]] || fail "The Vercel frontend build did not produce index.html."
        printf '%s\n' "$VERCEL_FRONTEND_FINGERPRINT" > "$VERCEL_FRONTEND_MARKER"
    fi
write_frontend_vercelignore
deploy_project "$FRONTEND_DIR" "$FRONTEND_PROJECT" "frontend" "source"
restore_vercelignore
# Android requires HTTPS 200, JSON and no redirects. Validate the production
# domain instead of assuming the successful Vite build was served correctly.
log "Verifying Android App Links website association"
python3 - "$FRONTEND_DOMAIN" "$STORELIMITLESS_APP_LINK_SHA256" <<'PY'
import json
import sys
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

url = "https://" + sys.argv[1] + "/.well-known/assetlinks.json"
with urllib.request.build_opener(NoRedirect()).open(url, timeout=30) as response:
    if response.status != 200 or response.headers.get_content_type() != "application/json":
        raise SystemExit("Android App Links association must return HTTP 200 application/json")
    data = json.loads(response.read(65536))
if not any(
    "delegate_permission/common.handle_all_urls" in entry.get("relation", [])
    and entry.get("target", {}).get("namespace") == "android_app"
    and entry["target"].get("package_name") == "com.storelimitless.mobile"
    and sys.argv[2] in entry["target"].get("sha256_cert_fingerprints", [])
    for entry in data
):
    raise SystemExit("Production Android App Links association does not match the signing certificate")
print("Android App Links association verified.")
PY
printf '\nFrontend deployed: https://%s\n' "$FRONTEND_DOMAIN"
