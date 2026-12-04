import {API_URL} from "../../../api.js";
import {endAuthSession} from "../utils.js";

/** @param {{message: string}} props */
export function PreviewMessage({message}) {
    return <div className="flex h-full flex-col items-center justify-center gap-3 px-6 text-sm text-[#898989]">
        <span className="material-symbols-outlined text-[30px]"
              aria-hidden="true">{message.startsWith("Loading") || message.startsWith("Preparing") ? "progress_activity" : "error"}</span>
        {message}
    </div>;
}

/**
 * Fetch a signed preview URL for an owned file.
 * @param {string} fileId
 * @param {string | null} [publicToken]
 * @returns {Promise<string>}
 */
export async function getPreviewUrl(fileId, publicToken, signal) {
    if (publicToken) return `${API_URL}/public/stream/${encodeURIComponent(publicToken)}`;

    const token = localStorage.getItem("token");
    if (!token) throw new Error("Your session has expired. Please sign in again.");
    const response = await fetch(`${API_URL}/auth/file/${fileId}/private-stream-link`, {
        method: "POST", headers: {Authorization: `Bearer ${token}`}, signal,
    });
    if (signal?.aborted) throw new DOMException("Preview closed", "AbortError");
    if (response.status === 401) {
        if (localStorage.getItem("token") === token) endAuthSession(token);
        throw new Error("Your session has expired. Please sign in again.");
    }
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not open this file.");
    if (!data.public_token) throw new Error("The server did not return a preview token.");
    return `${API_URL}/public/stream/${data.public_token}`;
}

/**
 * Select only the visible file contents for Ctrl+A / Cmd+A.
 * Stop propagation so the dashboard's global select-all shortcut does not
 * replace the browser text selection with a selection of every file.
 * @param {import("react").KeyboardEvent<HTMLElement>} event
 */
export function selectAllPreviewContent(event) {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== "a") return;

    event.preventDefault();
    event.stopPropagation();

    const selection = window.getSelection();
    if (!selection) return;

    const range = document.createRange();
    range.selectNodeContents(event.currentTarget);
    selection.removeAllRanges();
    selection.addRange(range);
}

