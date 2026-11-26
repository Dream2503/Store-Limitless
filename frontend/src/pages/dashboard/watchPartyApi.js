import {API_URL} from "../../api.js";
import {endAuthSession, getToken} from "./utils.js";

// Android can share rooms when it uses the hosted backend's Redis state.
// Its embedded fallback has isolated state and cannot host cross-device rooms.
export const watchPartiesAvailable = () => !window.AndroidTransfers
    || (typeof window.AndroidTransfers.openWatchPartyVideo === "function"
        && window.AndroidTransfers.isHostedBackend?.() === true);

export function partyId() {
    if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join("-");
}

export async function partyRequest(path, {method = "GET", body, signal} = {}) {
    const token = getToken();
    if (!token) throw new Error("Please sign in again.");
    const timeout = new AbortController();
    const timer = window.setTimeout(() => timeout.abort(), 12000);
    const abort = () => timeout.abort();
    if (signal?.aborted) abort();
    else signal?.addEventListener("abort", abort, {once: true});
    try {
        const response = await fetch(API_URL + "/auth/watch-parties" + path, {
            method, cache: "no-store", signal: timeout.signal,
            headers: {Authorization: "Bearer " + token, ...(body ? {"Content-Type": "application/json"} : {})},
            ...(body ? {body: JSON.stringify(body)} : {}),
        });
        if (response.status === 401 && getToken() === token) endAuthSession(token);
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            const error = new Error(typeof data.detail === "string" ? data.detail : "Watch party request failed (" + response.status + ").");
            error.status = response.status;
            throw error;
        }
        return data;
    } finally {
        window.clearTimeout(timer);
        signal?.removeEventListener("abort", abort);
    }
}

/** One presence ID per mounted room tab; unload delivery is best effort. */
export function createPartyPresence(base) {
    const id = partyId();
    const token = getToken();
    let left = false;
    return {id, leave() {
        if (left || !token) return;
        left = true;
        // Use the original session, not whatever account signs in after navigation.
        void fetch(API_URL + "/auth/watch-parties" + base + "/leave", {
            method: "POST", keepalive: true, cache: "no-store",
            headers: {Authorization: "Bearer " + token, "Content-Type": "application/json"},
            body: JSON.stringify({presence_id: id}),
        }).catch(() => {});
    }};
}

export const watchStreamUrl = token => API_URL + "/public/stream/" + encodeURIComponent(token);
