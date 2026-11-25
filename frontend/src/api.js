/**
 * Resolve the StoreLimitless API URL for packaged, deployed, and standalone Vite builds.
 *
 * Cloud deployments initially use the stable Vercel origin only to discover the
 * current Cloudflare Quick Tunnel. All normal API traffic then goes directly to
 * that tunnel. The Vercel URL remains a fallback when the backend is offline.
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
export const STABLE_API_PROXY_ORIGIN = "https://cdn-storelimitless.vercel.app";
const FALLBACK_API_URL = String(
    configuredApiUrl || STABLE_API_PROXY_ORIGIN
).replace(/\/+$/, "");

export let API_URL = FALLBACK_API_URL;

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
const usesDynamicTunnel = getOrigin(FALLBACK_API_URL) === STABLE_API_PROXY_ORIGIN;
let lastDiscoveryAttemptAt = 0;
let discoveryPromise = null;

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
        || !tunnel.hostname.toLowerCase().endsWith(".trycloudflare.com")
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
 * status, chunk transfers, public streams, and other API calls bypass Vercel.
 *
 * A failed refresh preserves the last working origin. On a first-load failure,
 * API_URL remains the stable Vercel fallback so the existing offline/error
 * handling remains available and the next scheduled refresh can retry.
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
                signal: controller.signal,
            });
            const payload = await response.json().catch(() => null);

            if (!response.ok) {
                throw new Error(payload?.error || `Tunnel discovery failed (HTTP ${response.status}).`);
            }

            API_URL = validateTunnelUrl(payload?.api_url);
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
export async function getDirectUploadApiUrl() {
    return initializeApiUrl();
}
