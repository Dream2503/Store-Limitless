/**
 * Resolve the StoreLimitless API URL for packaged, deployed, and standalone Vite builds.
 *
 * Cloud deployments initially use the stable Cloudflare origin only to discover the
 * current Cloudflare Quick Tunnel. All normal API traffic then goes directly to
 * that tunnel. The Worker is reserved for tunnel discovery/registration; normal API
 * requests are not sent through its proxy when the backend tunnel is offline.
 *
 * LOCAL runs serve the frontend on port 5173 and the API on port 8000. Derive
 * the API host from the browser URL so LAN clients use their reachable server
 * address (for example 192.168.10.6:8000), not a tunnel URL baked into a build.
 */
const runtimeApiUrl = window.STORELIMITLESS_CONFIG?.API_URL;
const localApiUrl = window.location.port === "5173"
    ? `${window.location.protocol}//${window.location.hostname}:8000`
    : "";

const configuredApiUrl = runtimeApiUrl || localApiUrl || import.meta.env.VITE_API_URL;
export const STABLE_API_PROXY_ORIGIN = "https://cdn.storelimitless.workers.dev";
const CLOUD_FRONTEND_ORIGIN = "https://storelimitless.vercel.app";
const FALLBACK_API_URL = String(
    configuredApiUrl === "https://cdn-storelimitless.vercel.app" ? STABLE_API_PROXY_ORIGIN : configuredApiUrl || STABLE_API_PROXY_ORIGIN
).replace(/\/+$/, "");

export let API_URL = FALLBACK_API_URL;

// Cloud shares are permanent; LOCAL and custom origins retain local links.
function usesCloudShareOrigin() {
    return usesDynamicTunnel || /^https:\/\/[^.]+\.trycloudflare\.com$/i.test(API_URL);
}
export function publicShareUrl(path) {
    return new URL(path, usesCloudShareOrigin() ? CLOUD_FRONTEND_ORIGIN : window.location.origin).toString();
}
export function publicMediaUrl(path) {
    return new URL(path, usesCloudShareOrigin() ? STABLE_API_PROXY_ORIGIN : API_URL).toString();
}

const TUNNEL_DISCOVERY_TIMEOUT_MS = 5000;
export const TUNNEL_REFRESH_INTERVAL_MS = 5 * 60 * 1000;
const TUNNEL_DISCOVERY_URL = `${STABLE_API_PROXY_ORIGIN}/api/current-upstream`;

function getOrigin(value) {
    try {
        return new URL(value).origin;
    } catch {
        return "";
    }
}

// Only the stable hosted API origin uses dynamic Quick Tunnel discovery.
// Local and custom/self-hosted deployments keep their explicitly configured URL.
const usesDynamicTunnel = getOrigin(FALLBACK_API_URL) === STABLE_API_PROXY_ORIGIN || (window.location.origin === CLOUD_FRONTEND_ORIGIN && /^https:\/\/[^.]+\.trycloudflare\.com$/i.test(FALLBACK_API_URL));
let lastDiscoveryAttemptAt = 0;
let discoveryPromise = null;
let activeTunnelOrigin = "";
let recoveryPromise = null;
const RECOVERY_INTERVAL_MS = 2000;
const RECOVERY_WINDOW_MS = 90000;

/**
 * Validate a registered Quick Tunnel URL before using it as the API origin.
 * @param {unknown} value
 * @returns {string}
 */
function validateTunnelUrl(value) {
    const candidate = typeof value === "string" ? value.trim() : "";
    let tunnel;

    try {
        tunnel = new URL(candidate);
    } catch {
        throw new Error("The tunnel registry returned an invalid backend URL.");
    }

    if (
        tunnel.protocol !== "https:"
        || !/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.trycloudflare\.com$/i.test(tunnel.hostname)
        || tunnel.username
        || tunnel.password
        || tunnel.port
        || tunnel.pathname !== "/"
        || tunnel.search
        || tunnel.hash
    ) {
        throw new Error("The tunnel registry returned an unsupported backend URL.");
    }

    return tunnel.origin;
}

/**
 * Discover and cache the current Cloudflare Quick Tunnel.
 *
 * This is a control-plane request, not a data/API proxy: after discovery, API_URL
 * is changed to the Quick Tunnel origin so authentication, metadata, upload
 * status, chunk transfers, public streams, and other API calls bypass the Worker.
 *
 * A failed refresh preserves the last working origin. On a first-load failure,
 * API_URL retains the stable origin only as a discovery seed; the request layer
 * blocks normal API traffic until a direct tunnel has been discovered.
 *
 * @param {{force?: boolean}} [options]
 * @returns {Promise<string>}
 */
export async function initializeApiUrl({force = false} = {}) {
    if (!usesDynamicTunnel) return API_URL;

    if (discoveryPromise) return discoveryPromise;

    if (
        !force
        && lastDiscoveryAttemptAt
        && Date.now() - lastDiscoveryAttemptAt < TUNNEL_REFRESH_INTERVAL_MS
    ) {
        return API_URL;
    }

    lastDiscoveryAttemptAt = Date.now();
    discoveryPromise = (async () => {
        const controller = new AbortController();
        const timeoutId = window.setTimeout(
            () => controller.abort(),
            TUNNEL_DISCOVERY_TIMEOUT_MS,
        );

        try {
            const response = await fetch(TUNNEL_DISCOVERY_URL, {
                method: "GET",
                headers: {Accept: "application/json"},
                cache: "no-store",
                credentials: "omit",
                redirect: "error",
                signal: controller.signal,
            });
            const payload = await response.json().catch(() => null);

            if (!response.ok) {
                throw new Error(payload?.error || `Tunnel discovery failed (HTTP ${response.status}).`);
            }

            API_URL = validateTunnelUrl(payload?.api_url);
            activeTunnelOrigin = API_URL;
            return API_URL;
        } catch (error) {
            const message = error?.name === "AbortError"
                ? "Timed out while discovering the current backend tunnel."
                : error?.message || "Could not discover the current backend tunnel.";
            console.warn(`StoreLimitless is keeping its previous API URL: ${message}`);
            return API_URL;
        } finally {
            window.clearTimeout(timeoutId);
        }
    })();

    try {
        return await discoveryPromise;
    } finally {
        discoveryPromise = null;
    }
}

/**
 * Resolve the API origin for browser-file chunks and clipboard payloads.
 * @returns {Promise<string>}
 */
export async function getDirectUploadApiUrl(options = {}) {
    const resolvedUrl = await initializeApiUrl(options);
    if (usesDynamicTunnel && !activeTunnelOrigin) {
        throw new Error("The Cloudflare backend tunnel is unavailable. Cannot start a direct upload.");
    }
    return resolvedUrl;
}

/** Cloudflare gateway responses that usually mean the Quick Tunnel is unavailable. */
const TUNNEL_FAILURE_STATUSES = new Set([520, 521, 522, 523, 524, 530]);
const SAFE_REPLAY_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const canReplay = request => SAFE_REPLAY_METHODS.has(request.method.toUpperCase()) ||
    (request.method === "POST" && /^\/auth\/file\/\d+\/(?:private-stream-link|download-link)$/.test(new URL(request.url).pathname));

function isTunnelUnavailableResponse(response) {
    if (TUNNEL_FAILURE_STATUSES.has(response.status)) return true;
    if (![502, 503, 504].includes(response.status)) return false;

    // FastAPI application errors are normally JSON. Treat gateway/server HTML
    // responses as tunnel failures, but do not rediscover on ordinary API 503s.
    const contentType = response.headers.get("content-type") || "";
    return !/application\/json/i.test(contentType);
}

/**
 * Refresh the tunnel only when the failed request still targets the active
 * origin. If another request already discovered a replacement, reuse it.
 * initializeApiUrl shares its in-flight promise across concurrent failures.
 *
 * @param {string} failedOrigin
 * @returns {Promise<string>}
 */
async function recoverTunnel(failedOrigin, nativeFetch) {
    if (!usesDynamicTunnel) return "";
    if (recoveryPromise) return recoveryPromise;
    if (activeTunnelOrigin && activeTunnelOrigin !== failedOrigin) return activeTunnelOrigin;
    recoveryPromise = (async () => {
        const deadline = Date.now() + RECOVERY_WINDOW_MS;
        do {
            const candidate = await initializeApiUrl({force: true});
            if (candidate !== STABLE_API_PROXY_ORIGIN) {
                const controller = new AbortController();
                const timeout = window.setTimeout(() => controller.abort(), TUNNEL_DISCOVERY_TIMEOUT_MS);
                try {
                    const response = await nativeFetch(new URL("/health", candidate).href, {
                        headers: {Accept: "application/json"},
                        credentials: "omit", cache: "no-store", redirect: "error",
                        signal: controller.signal,
                    });
                    const health = response.ok ? await response.json() : null;
                    if (health?.service === "StoreLimitless" && health?.status === "ok") return candidate;
                } catch { /* The new backend may still be starting. */ }
                finally { window.clearTimeout(timeout); }
            }
            if (Date.now() >= deadline) break;
            await new Promise(resolve => window.setTimeout(resolve, RECOVERY_INTERVAL_MS));
        } while (Date.now() < deadline);
        return "";
    })();
    try { return await recoveryPromise; }
    finally { recoveryPromise = null; }
}

/**
 * Install one transparent fetch recovery layer before React mounts.
 *
 * Requests addressed to the active Quick Tunnel are replayed at most once when
 * the browser reports a network failure or Cloudflare returns a tunnel-gateway
 * error. Request.clone() preserves replayable JSON, FormData, Blob and other
 * request bodies. Abort/cancel signals and non-replayable methods (including
 * POST/PATCH) are never retried; their server-side outcome may be unknown.
 */
export function installApiFetchRecovery() {
    if (!usesDynamicTunnel || window.__storeLimitlessFetchRecoveryInstalled) return;
    window.__storeLimitlessFetchRecoveryInstalled = true;

    const nativeFetch = window.fetch.bind(window);

    window.fetch = async (input, init) => {
        let request;
        try {
            request = new Request(input, init);
        } catch {
            return nativeFetch(input, init);
        }

        let requestUrl = new URL(request.url);
        let requestOrigin = requestUrl.origin;

        // The tunnel registry is the only client-side request that should reach
        // the stable Cloudflare API origin. Everything else targeting that origin,
        // or any old Quick Tunnel hostname, is sent directly to the latest tunnel.
        const isTunnelRegistryRequest = requestOrigin === STABLE_API_PROXY_ORIGIN
            && requestUrl.pathname === "/api/current-upstream";
        const isStableApiRequest = requestOrigin === STABLE_API_PROXY_ORIGIN;
        const isQuickTunnelRequest = requestUrl.protocol === "https:"
            && requestUrl.hostname.toLowerCase().endsWith(".trycloudflare.com");

        if (request.signal.aborted || isTunnelRegistryRequest || (!isStableApiRequest && !isQuickTunnelRequest)) {
            return nativeFetch(request);
        }

        if (!activeTunnelOrigin) {
            await recoverTunnel("", nativeFetch);
        }
        if (!activeTunnelOrigin) {
            throw new TypeError("The Cloudflare backend tunnel is unavailable. StoreLimitless could not discover a direct API connection.");
        }

        // A URL may have been constructed just before a background refresh
        // switched API_URL. Replace its old origin before sending any bytes.
        if (requestOrigin !== activeTunnelOrigin) {
            requestUrl = new URL(
                `${requestUrl.pathname}${requestUrl.search}${requestUrl.hash}`,
                activeTunnelOrigin,
            );
            request = new Request(requestUrl.href, request);
            requestOrigin = requestUrl.origin;
        }

        const replayRequest = request.clone();
        let firstResponse;

        try {
            firstResponse = await nativeFetch(request);
        } catch (error) {
            if (request.signal.aborted || !(error instanceof TypeError)) throw error;

            const replacementOrigin = await recoverTunnel(requestOrigin, nativeFetch);
            const methodCanBeReplayed = canReplay(request);
            if (request.signal.aborted || !methodCanBeReplayed || !replacementOrigin) throw error;

            const retryUrl = new URL(
                `${requestUrl.pathname}${requestUrl.search}${requestUrl.hash}`,
                replacementOrigin,
            );
            return nativeFetch(new Request(retryUrl.href, replayRequest));
        }

        if (!isTunnelUnavailableResponse(firstResponse)) return firstResponse;

        const replacementOrigin = await recoverTunnel(requestOrigin, nativeFetch);
        const methodCanBeReplayed = canReplay(request);
        if (request.signal.aborted || !replacementOrigin || !methodCanBeReplayed) return firstResponse;

        // Release the failed gateway response before opening the replacement
        // connection. The cloned request retains the original body for one retry.
        try {
            await firstResponse.body?.cancel();
        } catch {
            // A response body may already have been closed by the browser.
        }

        const retryUrl = new URL(
            `${requestUrl.pathname}${requestUrl.search}${requestUrl.hash}`,
            replacementOrigin,
        );
        return nativeFetch(new Request(retryUrl.href, replayRequest));
    };
}
