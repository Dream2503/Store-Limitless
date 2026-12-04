import {API_URL, FILE_ICONS} from "./constants.js";

/** Generate a unique identifier with compatibility for browsers lacking crypto.randomUUID(). */
export function createUniqueId() {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
        return crypto.randomUUID();
    }

    if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
        const bytes = new Uint8Array(16);
        crypto.getRandomValues(bytes);
        bytes[6] = (bytes[6] & 0x0f) | 0x40;
        bytes[8] = (bytes[8] & 0x3f) | 0x80;
        return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("").replace(
            /^(........)(....)(....)(....)(............)$/,
            "$1-$2-$3-$4-$5",
        );
    }

    // Older or restricted browsers may not expose Web Crypto at all.
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}

/** Stable key for storing per-view selection snapshots. */
export function makeSelectionViewKey(pathname, activeTab, searchQuery) {
    return JSON.stringify([pathname, activeTab, searchQuery]);
}

/** Select the icon/color pair for a file extension. */
export function getFileIcon(filename) {
    const extension = filename?.split(".").pop()?.toLowerCase();
    return FILE_ICONS[extension] || FILE_ICONS.default;
}

/** Format a date for display, returning a placeholder for invalid dates. */
export function formatDate(dateStr) {
    if (!dateStr) return "—";
    const date = new Date(dateStr);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleDateString("en-US", {month: "short", day: "numeric", year: "numeric"});
}

/** Return the supported preview category for a filename. */
export function getFileKind(filename) {
    const ext = filename?.split(".").pop()?.toLowerCase();
    if (["mp4", "mkv", "webm", "mov", "m4v"].includes(ext)) return "video";
    if (["jpg", "jpeg", "jpe", "jfif", "png", "apng", "gif", "webp", "bmp", "dib", "tif", "tiff", "avif", "heic", "heif", "svg", "ico"].includes(ext)) return "image";
    if (["mp3", "mp2", "mpa", "mpga", "m2a", "aac", "m4a", "m4b", "m4p", "m4r", "wav", "wave", "bwf", "rf64", "ogg", "oga", "opus", "spx", "weba", "flac", "fla", "aif", "aiff", "aifc", "au", "snd", "amr", "3ga", "caf", "wma", "ac3", "eac3", "dts", "ape", "mpc", "wv", "tta", "mka", "ra", "ram", "voc", "dss"].includes(ext)) return "audio";
    if (ext === "pdf") return "pdf";
    if (ext === "docx" || ext === "pptx") return ext;
    if (["md", "markdown", "mdown", "mkd"].includes(ext)) return "markdown";
    if (["txt", "text", "log", "csv", "tsv", "json", "jsonl", "xml", "yaml", "yml", "toml", "ini", "cfg", "conf", "env", "html", "htm", "css", "scss", "sass", "js", "jsx", "mjs", "cjs", "ts", "tsx", "py", "pyw", "ipynb", "c", "h", "cc", "cpp", "cxx", "hpp", "hh", "hxx", "rs", "go", "java", "kt", "kts", "swift", "rb", "php", "sh", "bash", "zsh", "fish", "sql", "r", "lua", "pl", "pm", "ex", "exs", "erl", "hrl", "hs", "lhs", "scala", "sc", "dart", "vue", "svelte", "graphql", "gql", "proto", "make", "cmake", "dockerfile", "gitignore", "editorconfig", "diff", "patch", "properties", "gradle",].includes(ext)) return "text";
    return null;
}

/**
 * Format a byte count using binary units (base 1024).
 * 1 KB = 1024 B, 1 MB = 1024 KB, and so on.
 * @param {number | string} bytes
 * @returns {string}
 */
export function formatFileSize(bytes) {
    const value = Number(bytes);
    if (!Number.isFinite(value) || value <= 0) return "0 B";

    const units = ["B", "KB", "MB", "GB", "TB", "PB", "EB"];
    const unitIndex = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1);
    const scaledValue = value / (1024 ** unitIndex);
    const decimals = unitIndex === 0 ? 0 : 2;

    return `${scaledValue.toLocaleString(undefined, {
        minimumFractionDigits: 0,
        maximumFractionDigits: decimals,
    })} ${units[unitIndex]}`;
}

/** Browser events emitted when an authenticated session starts or ends. */
export const AUTH_SESSION_START_EVENT = "storelimitless:session-started";
export const AUTH_SESSION_END_EVENT = "storelimitless:session-ended";

/** Revoke server-issued private links, clear the browser session, and cancel private work. */
export function endAuthSession(expectedToken, {revoke = true} = {}) {
    const currentToken = getToken();

    // An old request can finish after a new login. It must never revoke or clear
    // the newer session just because the previous token received a 401 response.
    if (expectedToken && currentToken !== expectedToken) return false;

    if (revoke && currentToken && typeof fetch === "function") {
        // Start revocation before clearing the bearer token. keepalive lets the small
        // request finish even if the browser navigates immediately after sign-out.
        void fetch(`${API_URL}/auth/logout`, {
            method: "POST",
            headers: {Authorization: `Bearer ${currentToken}`},
            cache: "no-store",
            keepalive: true,
        }).then((response) => {
            if (!response.ok) {
                throw new Error(`Session revocation failed (HTTP ${response.status}).`);
            }
        }).catch((error) => console.warn("Could not revoke the signed-out session on the server:", error));
    }

    localStorage.removeItem("token");
    try {
        window.AndroidAuth?.clearToken?.();
    } catch (error) {
        console.warn("Could not clear the native Android session copy:", error);
    }
    if (typeof window !== "undefined") {
        window.dispatchEvent(new Event(AUTH_SESSION_END_EVENT));
    }
    return true;
}

/** Explicit logout must confirm durable revocation before discarding the token. */
export async function logoutAuthSession() {
    const token = getToken();
    if (!token) return endAuthSession(undefined, {revoke: false});

    const response = await fetch(`${API_URL}/auth/logout`, {
        method: "POST",
        headers: {Authorization: `Bearer ${token}`},
        cache: "no-store",
        keepalive: true,
    });
    if (!response.ok && response.status !== 401) {
        throw new Error("Could not revoke this device's session. Please retry logout.");
    }

    // If a different login completed during the request, leave it untouched.
    return endAuthSession(token, {revoke: false});
}

/**
 * Save the bearer token to browser storage and, in the Android app, native
 * app-private storage. The native write is synchronous so it is durable before
 * the login flow navigates away from the form.
 */
export function setAuthToken(token) {
    const value = String(token || "");
    if (!value) throw new Error("Cannot save an empty login token.");
    localStorage.setItem("token", value);
    try {
        window.AndroidAuth?.saveToken?.(value);
    } catch (error) {
        console.warn("Could not save the native Android session copy:", error);
    }
}

/** Read the current bearer token, restoring it from native storage when needed. */
export function getToken() {
    const browserToken = localStorage.getItem("token");
    if (browserToken) return browserToken;

    try {
        const nativeToken = window.AndroidAuth?.getSavedToken?.();
        if (nativeToken) {
            localStorage.setItem("token", nativeToken);
            return nativeToken;
        }
    } catch (error) {
        console.warn("Could not restore the native Android session copy:", error);
    }
    return null;
}

/** Convert a stored folder path into its dashboard route. */
export function folderPathToRoute(folderPath) {
    const segments = (folderPath || "").split("/").filter(Boolean);
    const relativeSegments = segments[0] === "home" ? segments.slice(1) : segments;
    return `/home${relativeSegments.length ? `/${relativeSegments.map(encodeURIComponent).join("/")}` : ""}`;
}

/** Decode a URL path segment without failing on malformed percent escapes. */
export function decodePathSegment(segment) {
    try {
        return decodeURIComponent(segment);
    } catch {
        return segment;
    }
}

/** Choose a single selected folder's name, otherwise the common parent folder. */
export function zipSelectionName(items, currentPath = "", rootName = "home") {
    const split = value => String(value ?? "").split("/").filter(Boolean);
    // Dashboard represents /home as an empty directory; normalize both forms.
    const parentPath = value => {
        const parts = split(value);
        return parts.length ? parts : [rootName];
    };
    if (items.length === 1 && items[0].type === "folder") {
        const folder = items[0];
        return folder.name || split(folder.path ?? folder.object?.path).at(-1) || rootName;
    }
    const parents = items.map(item => {
        if (item.type === "folder") {
            const path = item.path ?? item.object?.path;
            return path ? parentPath(split(path).slice(0, -1).join("/")) : parentPath(currentPath);
        }
        return parentPath(item.directory ?? item.object?.directory ?? item.folder_path ?? currentPath);
    });
    const common = parents[0]?.slice() ?? parentPath(currentPath);
    for (const parent of parents.slice(1)) {
        let length = 0;
        while (length < common.length && length < parent.length && common[length] === parent[length]) length++;
        common.length = length;
    }
    return common.at(-1) || rootName;
}

/** Compare numeric database IDs, including string-form BIGINTs, without lexicographic sorting. */
export function compareFileIds(left, right) {
    const parse = value => /^\d+$/.test(String(value ?? "")) ? BigInt(String(value)) : null;
    const a = parse(left?.id), b = parse(right?.id);
    if (a === b) return 0;
    if (a === null) return -1;
    if (b === null) return 1;
    return a < b ? -1 : 1;
}

// The native selector is authoritative on Android. Desktop LOCAL executables
// explicitly advertise their mode through the server's runtime config.
export function localTransferCacheMode() {
    if (typeof window === "undefined") return null;
    const bridge = window.AndroidTransfers;
    if (bridge) {
        try {
            return typeof bridge.clearTransferCache === "function" &&
                typeof bridge.isHostedBackend === "function" && bridge.isHostedBackend() === false
                ? "android" : null;
        } catch {
            return null;
        }
    }

    if (window.STORELIMITLESS_CONFIG?.HOST_MODE !== "LOCAL") return null;
    try {
        const page = new URL(window.location.href);
        const api = new URL(API_URL);
        // The packaged LOCAL frontend and API share the browser's hostname.
        // Never send a destructive request to the hosted gateway or tunnel.
        if (page.protocol !== "http:" || page.port !== "5173" ||
            api.protocol !== page.protocol || api.hostname !== page.hostname ||
            api.port !== "8000" || api.username || api.password ||
            api.pathname !== "/" || api.search || api.hash) return null;
        return "desktop";
    } catch {
        return null;
    }
}

export function canClearLocalTransferCache() {
    return localTransferCacheMode() !== null;
}
