import {API_URL, getDirectUploadApiUrl} from "../../api.js";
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


/** Direct tunnel WebSocket. Bearer token is sent only in the first frame,
 * never in the URL; a reconnect starts from authoritative room state. */
export function connectPartySocket(path, {auth = () => ({}), onData, onConnection, onTerminal}) {
    let socket = null, stopped = false, ready = false, retry = 0, reconnectTimer, heartbeatTimer;
    let lastMessage = 0, rtt = 0, authSent = 0, ping = null;
    let latest = null, inFlight = null, sequence = 0;
    const terminal = new Set([400, 401, 403, 404, 410, 413, 422]);
    const clear = () => {
        window.clearTimeout(reconnectTimer);
        window.clearInterval(heartbeatTimer);
        ready = false;
        latest = null;
        inFlight = null;
        ping = null;
    };
    const close = () => {
        stopped = true;
        clear();
        if (socket && socket.readyState < WebSocket.CLOSING) socket.close(1000);
        socket = null;
    };
    const fail = (status, detail) => {
        if (status === 401) {
            const token = getToken();
            if (token && token === authenticatedToken) endAuthSession(token);
        }
        close();
        onTerminal?.(detail);
    };
    let authenticatedToken = null;
    const drain = () => {
        if (!ready || !socket || socket.readyState !== WebSocket.OPEN || inFlight || !latest) return;
        if (socket.bufferedAmount > 65536) return;
        const id = ++sequence;
        const state = latest;
        latest = null;
        inFlight = {id, sentAt: performance.now()};
        try { socket.send(JSON.stringify({type:"playback", id, state})); }
        catch { socket.close(); }
    };
    const reconnect = () => {
        clear();
        if (stopped) return;
        onConnection?.(false);
        const delay = Math.min(15000, 500 * 2 ** Math.min(retry++, 5)) * (0.8 + Math.random() * 0.4);
        reconnectTimer = window.setTimeout(() => void open(), delay);
    };
    const open = async () => {
        if (stopped) return;
        let current;
        try {
            // Vercel is discovery only. Redis events travel over the direct
            // Cloudflare tunnel (or configured LAN/self-hosted API).
            const origin = await getDirectUploadApiUrl({force: retry > 0});
            if (stopped) return;
            const token = getToken();
            if (!token) { fail(401, "Please sign in again."); return; }
            authenticatedToken = token;
            const url = new URL(origin + "/auth/watch-parties/ws" + path);
            if (!["http:", "https:"].includes(url.protocol)) throw new Error("Invalid API URL");
            url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
            current = new WebSocket(url.href);
            socket = current;
            lastMessage = performance.now();
            current.onopen = () => {
                if (stopped || socket !== current) return;
                authSent = performance.now();
                current.send(JSON.stringify({type:"auth", token, ...auth()}));
            };
            current.onmessage = event => {
                if (stopped || socket !== current) return;
                let data;
                try { data = JSON.parse(event.data); } catch { current.close(); return; }
                lastMessage = performance.now();
                if (data.type === "error") {
                    if (terminal.has(data.status)) fail(data.status, data.detail);
                    else current.close();
                    return;
                }
                if (data.type === "pong") {
                    if (ping && data.id === ping.id) {
                        const sample = lastMessage - ping.sentAt;
                        rtt = rtt ? rtt * 0.75 + sample * 0.25 : sample;
                        ping = null;
                    }
                    return;
                }
                if (data.type === "ack") {
                    if (inFlight?.id === data.id) { inFlight = null; drain(); }
                    return;
                }
                if (!["snapshot", "notifications", "playback"].includes(data.type)) return;
                if (!ready) {
                    if (!["snapshot", "notifications"].includes(data.type)) return;
                    rtt = Math.min(2000, lastMessage - authSent);
                    ready = true;
                    retry = 0;
                    onConnection?.(true);
                }
                onData(data, lastMessage - Math.min(1000, rtt / 2));
            };
            current.onerror = () => { if (socket === current && !stopped) current.close(); };
            current.onclose = event => {
                if (stopped || socket !== current) return;
                socket = null;
                if (terminal.has(event.code - 4000)) {
                    fail(event.code - 4000, "Watch party access is no longer available.");
                } else reconnect();
            };
            heartbeatTimer = window.setInterval(() => {
                if (socket !== current || stopped) return;
                const now = performance.now();
                if (now - lastMessage > 15000 || (inFlight && now - inFlight.sentAt > 10000)
                    || current.bufferedAmount > 262144) { current.close(); return; }
                if (current.readyState === WebSocket.OPEN && ready) {
                    if (!ping || now - ping.sentAt > 5000) {
                        ping = {id: ++sequence, sentAt: now};
                        try { current.send(JSON.stringify({type:"ping", id:ping.id})); } catch { current.close(); }
                    }
                    drain();
                }
            }, 3000);
        } catch {
            if (current) current.close();
            else reconnect();
        }
    };
    onConnection?.(false);
    void open();
    return {close, publish(state) {
        if (!ready) return; // Never replay stale positions after reconnect.
        latest = state;
        drain();
    }};
}
