import {getDirectUploadApiUrl} from "../../api.js";
import {endAuthSession, getToken} from "./utils.js";

const DATABASE_NAME = "storelimitless-offline-cache";
const DATABASE_VERSION = 1;
const CLIPBOARD_STORE = "clipboard";
const memoryFallback = new Map();
const inFlightSyncs = new Map();
let databasePromise = null;

/** Decode the JWT subject so a refreshed login token reuses the same local cache. */
function getAccountKey(token) {
    try {
        const encoded = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
        const padded = encoded.padEnd(Math.ceil(encoded.length / 4) * 4, "=");
        const payload = JSON.parse(atob(padded));
        if (typeof payload.sub === "string" && payload.sub) return `user:${payload.sub}`;
    } catch {
        // Fall back to a session-specific key for non-JWT test or custom tokens.
    }
    return `session:${token}`;
}

function openDatabase() {
    if (databasePromise) return databasePromise;
    databasePromise = new Promise((resolve, reject) => {
        if (typeof indexedDB === "undefined") {
            reject(new Error("Persistent browser storage is unavailable."));
            return;
        }

        const request = indexedDB.open(DATABASE_NAME, DATABASE_VERSION);
        request.onupgradeneeded = () => {
            const database = request.result;
            if (!database.objectStoreNames.contains(CLIPBOARD_STORE)) {
                database.createObjectStore(CLIPBOARD_STORE, {keyPath: "account"});
            }
        };
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error || new Error("Could not open local clipboard storage."));
        request.onblocked = () => reject(new Error("Local clipboard storage is blocked by another app window."));
    }).catch((error) => {
        databasePromise = null;
        throw error;
    });
    return databasePromise;
}

/** Read the last fully synchronised clipboard snapshot from persistent local storage. */
export async function readClipboardCache(token) {
    if (!token) return null;
    const account = getAccountKey(token);
    try {
        const database = await openDatabase();
        return await new Promise((resolve, reject) => {
            const transaction = database.transaction(CLIPBOARD_STORE, "readonly");
            const request = transaction.objectStore(CLIPBOARD_STORE).get(account);
            request.onsuccess = () => {
                const items = request.result?.items;
                resolve(Array.isArray(items) ? items : null);
            };
            request.onerror = () => reject(request.error || new Error("Could not read the local clipboard."));
            transaction.onabort = () => reject(transaction.error || new Error("Local clipboard read was aborted."));
        });
    } catch (error) {
        console.warn("StoreLimitless could not read its persistent clipboard cache:", error);
        return memoryFallback.get(account) ?? null;
    }
}

/** Persist the clipboard snapshot locally; storage failures never block server operations. */
export async function writeClipboardCache(token, items) {
    if (!token) return false;
    const account = getAccountKey(token);
    const snapshot = Array.isArray(items) ? items : [];
    memoryFallback.set(account, snapshot);

    try {
        const database = await openDatabase();
        await new Promise((resolve, reject) => {
            const transaction = database.transaction(CLIPBOARD_STORE, "readwrite");
            transaction.objectStore(CLIPBOARD_STORE).put({
                account,
                items: snapshot,
                updatedAt: Date.now(),
            });
            transaction.oncomplete = resolve;
            transaction.onerror = () => reject(transaction.error || new Error("Could not save the local clipboard."));
            transaction.onabort = () => reject(transaction.error || new Error("Local clipboard write was aborted."));
        });

        // Ask browsers to retain this local cache between sessions when supported.
        if (navigator.storage?.persist) {
            void navigator.storage.persist().catch(() => false);
        }
        return true;
    } catch (error) {
        console.warn("StoreLimitless could not persist its clipboard cache:", error);
        return false;
    }
}

/** Fetch the authoritative backend clipboard and replace the local account snapshot. */
export function syncClipboardCache(token = getToken()) {
    if (!token) return Promise.resolve([]);

    const account = getAccountKey(token);
    const syncKey = `${account}:${token}`;
    const pending = inFlightSyncs.get(syncKey);
    if (pending) return pending;

    const request = (async () => {
        const apiUrl = await getDirectUploadApiUrl();
        const response = await fetch(`${apiUrl}/auth/clipboard`, {
            method: "GET",
            headers: {Authorization: `Bearer ${token}`, Accept: "application/json"},
            cache: "no-store",
        });
        const payload = await response.json().catch(() => null);

        if (response.status === 401) {
            if (getToken() === token) endAuthSession(token);
            throw new Error("Your session has expired. Sign in again to sync your clipboard.");
        }
        if (!response.ok) {
            throw new Error(payload?.detail || payload?.message || `Could not sync clipboard (HTTP ${response.status}).`);
        }

        const items = Array.isArray(payload?.items) ? payload.items : [];
        await writeClipboardCache(token, items);
        return items;
    })();

    inFlightSyncs.set(syncKey, request);
    request.then(
        () => { if (inFlightSyncs.get(syncKey) === request) inFlightSyncs.delete(syncKey); },
        () => { if (inFlightSyncs.get(syncKey) === request) inFlightSyncs.delete(syncKey); },
    );
    return request;
}
