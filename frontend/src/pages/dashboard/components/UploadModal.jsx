import {useEffect, useRef, useState} from "react";
import {useNavigate, useSearchParams} from "react-router-dom";
import {getFilesFromDrop, getUploadRelativePath, sortUploadFiles} from "../uploadFiles.js";
import {formatFileSize} from "../utils.js";
import {API_URL, getDirectUploadApiUrl} from "../../../api.js";

/** @typedef {{cancelled: boolean, paused: boolean, pauseWaiters?: Array<() => void>}} UploadCancelToken */
/** @typedef {Error & {fatal?: boolean, queueFatal?: boolean, tunnelUnavailable?: boolean}} UploadRequestError */

/** Attach the relative paths collected by the Android Storage Access Framework. */
const applyNativeFolderPaths = (selectedFiles) => {
    const mapping = window.__storeLimitlessFolderPaths;
    if (!Array.isArray(mapping) || !mapping.length) return selectedFiles;

    selectedFiles.forEach((file, index) => {
        const relativePath = String(mapping[index]?.relativePath || file.webkitRelativePath || file.name);
        if (relativePath) {
            Object.defineProperty(file, "storeLimitlessRelativePath", {
                value: relativePath,
                configurable: true,
            });
        }
    });
    delete window.__storeLimitlessFolderPaths;
    return selectedFiles;
};

const isStoreLimitlessShareUrl = (value) => {
    try {
        const pathname = new URL(String(value ?? "").trim()).pathname;
        return /^\/(?:s|view)\/[^/]+\/?$/.test(pathname)
            || /^\/public\/(?:stream|download)\/[^/]+\/?$/.test(pathname);
    } catch {
        return false;
    }
};

// Keep browser-to-Colab requests small so receive progress advances smoothly.
// This is separate from the Discord storage part size configured by the backend.
const CHUNK_SIZE = 1 * 1024 * 1024;
// Keep a bounded set of concurrent requests while the browser multiplexes them.
const PARALLEL_CHUNKS = 8;
const MAX_CHUNK_ATTEMPTS = 3;

// Supabase-style classes
const labelClass = "block text-sm text-[#b4b4b4] mb-2";
const optionBase = "inline-flex items-center justify-center gap-2 rounded-md border px-4 py-3 text-sm transition-colors disabled:cursor-not-allowed disabled:opacity-50";
const optionOn = "border-[#3ecf8e]/40 bg-[#3ecf8e]/10 text-[#3ecf8e]";
const optionOff = "border-[#363636] bg-[#1f1f1f] text-[#b4b4b4] hover:border-[#4d4d4d] hover:bg-[#232323] hover:text-[#fafafa]";

/**
 * Convert a stored directory path into the upload page’s dashboard route.
 * @param {string} directory
 * @returns {string}
 */
const directoryToRoute = (directory) => {
    const segments = (directory || "/home").split("/").filter(Boolean);
    const relativeSegments = segments[0] === "home" ? segments.slice(1) : segments;
    return `/home${relativeSegments.length ? `/${relativeSegments.map(encodeURIComponent).join("/")}` : ""}`;
};

/**
 * Render the file and URL upload workflow.
 * @param {{modal?: boolean, targetDirectory?: string, onClose?: (() => void) | null, initialFiles?: File[]}} [props={}]
 * @returns {import("react").ReactElement}
 */
export default function UploadPage({modal = false, targetDirectory = "", onClose = null, initialFiles = []} = {}) {
    const navigate = useNavigate();
    const [searchParams] = useSearchParams();

    // Current directory from dashboard
    const directory = targetDirectory || searchParams.get("directory") || "/home";

    // Upload states
    /** @type {[File[], import("react").Dispatch<import("react").SetStateAction<File[]>>]} */
    const [files, setFiles] = useState(() => sortUploadFiles(initialFiles || []));
    const [link, setLink] = useState("");
    // One non-empty line is one import; the current upload loop processes them in order.
    const links = link.split(/\r?\n/).map((value) => value.trim()).filter(Boolean);
    /** @type {["file" | "link", import("react").Dispatch<import("react").SetStateAction<"file" | "link">>]} */
    const [uploadMode, setUploadMode] = useState("file");

    // Other states
    const [message, setMessage] = useState("");
    const [status, setStatus] = useState("idle");
    const [dragOver, setDragOver] = useState(false);
    const [queueProgress, setQueueProgress] = useState({current: 0, total: 0});
    const [torrentSelectionQueue, setTorrentSelectionQueue] = useState([]);
    const [torrentSelectionIndex, setTorrentSelectionIndex] = useState(0);
    const [torrentSelections, setTorrentSelections] = useState({});
    const [torrentSelectionReady, setTorrentSelectionReady] = useState(false);
    const [torrentSelectionModal, setTorrentSelectionModal] = useState(false);
    const [torrentPreviewLoading] = useState(false);
    const uploadButtonRef = useRef(null);
    const uploadRunRef = useRef(false);
    const keyboardActionsRef = useRef({isUploadDisabled: true, directory, navigate});

    /**
     * Wait for a specified number of milliseconds.
     * @param {number} milliseconds
     * @returns {Promise<void>}
     */
    const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

    const waitWhilePaused = async (control) => {
        while (control?.paused && !control.cancelled) {
            await new Promise((resolve) => {
                if (!Array.isArray(control.pauseWaiters)) control.pauseWaiters = [];
                control.pauseWaiters.push(resolve);
            });
        }
        if (control?.cancelled) throw new Error("Upload task was cancelled.");
    };

    const pauseInterruptError = () => {
        const error = new Error("Chunk interrupted for pause.");
        error.paused = true;
        error.fatal = false;
        return error;
    };

    const notifyPauseWaiters = (control) => {
        const waiters = Array.isArray(control?.pauseWaiters) ? control.pauseWaiters.splice(0) : [];
        for (const resolve of waiters) resolve();
    };

    /**
     * Wait for one file's terminal state from the shared full-queue snapshot.
     * The dashboard performs the only HTTP poll: GET /auth/upload-batches.
     * @param {{batchId: string, itemIndex: number}} batchContext
     * @param {UploadCancelToken | null} cancelToken
     * @returns {Promise<void>}
     */
    const waitForBatchItemCompletion = (batchContext, cancelToken = null) => new Promise((resolve, reject) => {
        let settled = false;

        const wakeOnControlChange = () => checkSnapshot(window.__storeLimitlessUploadBatchesSnapshot);

        const finish = (error = null) => {
            if (settled) return;
            settled = true;
            window.removeEventListener("storelimitless:upload-batches-snapshot", handleSnapshot);
            if (Array.isArray(cancelToken?.pauseWaiters)) {
                const waiterIndex = cancelToken.pauseWaiters.indexOf(wakeOnControlChange);
                if (waiterIndex >= 0) cancelToken.pauseWaiters.splice(waiterIndex, 1);
            }
            if (error) reject(error);
            else resolve();
        };

        const checkSnapshot = (snapshot) => {
            if (settled) return;
            if (cancelToken?.cancelled) {
                finish(new Error("Upload task was cancelled."));
                return;
            }

            const batches = Array.isArray(snapshot) ? snapshot : [];
            const batch = batches.find((entry) => String(entry.batch_id) === String(batchContext.batchId));
            if (!batch) return;

            const batchStatus = String(batch.status || "queued").toLowerCase();
            const item = Array.isArray(batch.items) ? batch.items[batchContext.itemIndex] : null;
            if (!item) return;

            const itemStatus = String(item.status || "queued").toLowerCase();
            if (itemStatus === "completed") {
                finish();
            } else if (itemStatus === "cancelled" || batchStatus === "cancelled") {
                finish(new Error(`${item.name || "Upload"} was cancelled.`));
            } else if (["error", "failed", "skipped"].includes(itemStatus) || batchStatus === "error") {
                finish(new Error(String(item.message || batch.message || `${item.name || "Upload"} failed.`)));
            }
        };

        const handleSnapshot = (event) => checkSnapshot(event.detail);
        window.addEventListener("storelimitless:upload-batches-snapshot", handleSnapshot);
        if (cancelToken) {
            if (!Array.isArray(cancelToken.pauseWaiters)) cancelToken.pauseWaiters = [];
            cancelToken.pauseWaiters.push(wakeOnControlChange);
        }
        checkSnapshot(window.__storeLimitlessUploadBatchesSnapshot);
    });

    // ==========================================
    // Send ONE chunk (several of these run in parallel)
    // ==========================================
    /**
     * Send one file chunk and track its XMLHttpRequest in this job’s set.
     * @param {string} uploadApiUrl Direct API origin for the chunk body.
     * @param {string} jobId
     * @param {Blob} blob
     * @param {number} offset
     * @param {number} totalSize
     * @param {Set<XMLHttpRequest>} jobXhrs
     * @returns {Promise<void>}
     */
    const sendChunk = (uploadApiUrl, jobId, blob, offset, totalSize, jobXhrs) => new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        jobXhrs.add(xhr);

        const done = () => jobXhrs.delete(xhr);

        xhr.open("PUT", `${uploadApiUrl}/public/upload/${encodeURIComponent(jobId)}/chunk?offset=${offset}&total=${totalSize}`);
        xhr.setRequestHeader("Authorization", `Bearer ${localStorage.getItem("token")}`);
        xhr.setRequestHeader("Content-Type", "application/octet-stream");

        xhr.onload = () => {
            done();

            if (xhr.status >= 200 && xhr.status < 300) {
                resolve();
                return;
            }

            let errorMessage = `Chunk upload failed (${xhr.status})`;

            try {
                const response = JSON.parse(xhr.responseText);
                errorMessage = response.detail || response.error || errorMessage;
            } catch {
                // Keep the HTTP status message if the response is not JSON.
            }

            const error = new Error(errorMessage);
            const responseType = xhr.getResponseHeader("content-type") || "";
            error.tunnelUnavailable = [520, 521, 522, 523, 524, 530].includes(xhr.status)
                || (
                    [502, 503, 504].includes(xhr.status)
                    && !/application\/json/i.test(responseType)
                );
            // The backend rejects chunks that arrive after the pause flag is set.
            // This is a resumable interruption, not a permanent 4xx failure.
            error.paused = xhr.status === 409 && /upload is paused/i.test(errorMessage);
            error.fatal = xhr.status >= 400 && xhr.status < 500 && !error.paused;
            reject(error);
        };

        xhr.onerror = () => {
            done();
            const error = new Error("Network error while sending the file.");
            error.tunnelUnavailable = true;
            reject(error);
        };

        xhr.onabort = () => {
            done();
            // The worker retries this same byte range after the pause is lifted.
            reject(pauseInterruptError());
        };

        xhr.send(blob);
    });

    /**
     * Upload a file in parallel chunks with retries and per-job cancellation.
     * Progress is read from the backend's live chunk-receive counters through
     * GET /auth/upload-batches; browser progress events never issue HTTP requests.
     * @param {string} jobId
     * @param {File} selectedFile
     * @param {string} uploadApiUrl Direct API origin for the chunk bodies.
     * @param {UploadCancelToken} cancelToken
     * @param {Set<XMLHttpRequest>} jobXhrs
     * @param {() => boolean} isItemCancelled
     * @returns {Promise<void>}
     */
    const uploadFileInChunks = async (jobId, selectedFile, uploadApiUrl, cancelToken, jobXhrs, isItemCancelled = () => false) => {
        const totalSize = selectedFile.size;
        // An empty file still sends one (empty) chunk so the server can finish.
        const chunkCount = Math.max(1, Math.ceil(totalSize / CHUNK_SIZE));
        let nextIndex = 0;

        // Each lane keeps taking the next unsent chunk, so chunks start in order.
        /**
         * Upload successive chunks until this worker reaches the end of the file.
         * @returns {Promise<void>}
         */
        const lane = async () => {
            while (!cancelToken.cancelled && !isItemCancelled()) {
                await waitWhilePaused(cancelToken);
                if (cancelToken.cancelled || isItemCancelled()) throw new Error("File upload was cancelled.");
                const index = nextIndex++;

                if (index >= chunkCount) return;

                const start = index * CHUNK_SIZE;
                const end = Math.min(start + CHUNK_SIZE, totalSize);
                const blob = selectedFile.slice(start, end);

                for (let attempt = 1; ; attempt++) {
                    await waitWhilePaused(cancelToken);
                    if (cancelToken.cancelled || isItemCancelled()) {
                        throw new Error("File upload was cancelled.");
                    }

                    try {
                        await sendChunk(uploadApiUrl, jobId, blob, start, totalSize, jobXhrs);
                        break;
                    } catch (error) {
                        if (isItemCancelled()) {
                            throw new Error("File upload was cancelled.", {cause: error});
                        }
                        if (cancelToken.cancelled) {
                            throw error;
                        }

                        // Pause conflicts and browser aborts must not consume retry
                        // attempts. Wait for Resume, then resend the exact same range.
                        if (error.paused || cancelToken.paused) {
                            // A server-side pause can be requested from another signed-in
                            // tab/device. Mirror the 409 pause response locally so this
                            // worker waits for the shared batch status to report Resume.
                            if (error.paused) cancelToken.paused = true;
                            await waitWhilePaused(cancelToken);
                            continue;
                        }

                        if (error.tunnelUnavailable) {
                            // The cached Quick Tunnel may have changed after a
                            // backend restart. Discovery is shared across concurrent
                            // chunk failures; each worker then retries its same range.
                            try {
                                uploadApiUrl = await getDirectUploadApiUrl({force: true});
                            } catch {
                                // Keep the previous URL and let the bounded retry
                                // policy below report a useful transfer error.
                            }
                        }

                        if (error.fatal || attempt >= MAX_CHUNK_ATTEMPTS) {
                            throw error;
                        }

                        await waitWhilePaused(cancelToken);
                        await sleep(1000 * attempt);
                    }
                }
            }
        };

        await Promise.all(Array.from({length: Math.min(PARALLEL_CHUNKS, chunkCount)}, lane));
        if (isItemCancelled()) throw new Error("File upload was cancelled.");
    };

    /**
     * Create upload jobs and begin file-chunk transfers or link imports.
     * @returns {Promise<void>}
     */
    const handleUpload = async () => {
        if (uploadMode === "file" && files.length === 0) return;
        if (uploadMode === "link" && links.length === 0) return;

        if (uploadMode === "link") {
            if (links.length !== 1) {
                setMessage("Enter one link per upload task.");
                setStatus("error");
                return;
            }
            for (const [index, value] of links.entries()) {
                try {
                    const parsed = new URL(value);
                    const isHttp = ["http:", "https:"].includes(parsed.protocol);
                    const topics = [...parsed.searchParams.entries()]
                        .filter(([key]) => key.toLowerCase() === "xt")
                        .map(([, topic]) => topic);
                    const isMagnet = parsed.protocol === "magnet:" && value.toLowerCase().startsWith("magnet:?") && topics.some((topic) => /^(urn:btih:|urn:btmh:)/i.test(topic));
                    if (!isHttp && !isMagnet) throw new Error();
                } catch {
                    setMessage(`Invalid HTTP(S) URL or torrent magnet on line ${index + 1}: ${value}`);
                    setStatus("error");
                    return;
                }
            }
        }

        const torrentLinks = uploadMode === "link" ? links.map((value, index) => ({
            value, index
        })).filter(({value}) => value.toLowerCase().startsWith("magnet:?")) : [];
        const youtubePlaylistLinks = uploadMode === "link" ? links.map((value, index) => ({value, index})).filter(({value}) => {
            try {
                const parsed = new URL(value);
                const host = parsed.hostname.toLowerCase();
                return ["http:", "https:"].includes(parsed.protocol)
                    && (host === "youtu.be" || host === "youtube.com" || host.endsWith(".youtube.com"))
                    && Boolean(parsed.searchParams.get("list"));
            } catch {
                return false;
            }
        }) : [];
        const httpDirectoryLinks = uploadMode === "link" ? links.map((value, index) => ({value, index})).filter(({value}) => {
            try {
                const parsed = new URL(value);
                return ["http:", "https:"].includes(parsed.protocol) && parsed.pathname.endsWith("/");
            } catch {
                return false;
            }
        }) : [];

        if (youtubePlaylistLinks.length && links.length !== 1) {
            setMessage("Submit one YouTube playlist per import task so you can select its videos.");
            setStatus("error");
            return;
        }
        if (uploadRunRef.current) return;
        uploadRunRef.current = true;
        setStatus("uploading");
        setMessage("");

        const token = localStorage.getItem("token");
        if (!token) {
            uploadRunRef.current = false;
            navigate("/");
            return;
        }

        // Sort the final queue independently of the browser/filesystem enumeration order.
        // This is the order used by the sequential upload worker below.
        const filesWithPaths = uploadMode === "file" ? sortUploadFiles(files).map((selectedFile) => ({
            file: selectedFile, relativePath: getUploadRelativePath(selectedFile),
        })) : [];
        const queueItems = uploadMode === "file" ? filesWithPaths.map(({file, relativePath}) => ({
            file,
            relativePath,
            baseDirectory: directory,
            name: relativePath,
            size: file.size,
            status: "queued",
            message: "Queued",
        })) : links.map((value, index) => ({
            // Do not publish pending URLs to the server before their turn starts.
            name: isStoreLimitlessShareUrl(value) ? `StoreLimitless copy ${index + 1}` : `Link ${index + 1}`,
            size: 0,
            status: "queued",
            message: "Queued",
        }));
        const queueTotal = queueItems.length;
        // The browser owns queue order and actual submission; server-side tray records hold lightweight task metadata.
        let activeQueueIndex = 0;
        setQueueProgress({current: 0, total: queueTotal});
        let batchIds = [];
        let batchId = "";
        let batchTransfer = null;
        let cancelToken = {cancelled: false, paused: false, pauseWaiters: []};

        let isQueueRunner = false;
        let sharedFileQueue = null;

        try {
            const batchItemPayload = (item) => {
                const relativeParts = String(item.relativePath || "").split("/").filter(Boolean);
                relativeParts.pop();
                const baseDirectory = String(item.baseDirectory || item.directory || directory).replace(/\/$/, "");
                const destinationDirectory = relativeParts.length
                    ? `${baseDirectory}/${relativeParts.join("/")}`
                    : baseDirectory;

                return {
                    name: String(item.name || "Upload item"),
                    size: Math.max(0, Number(item.size) || 0),
                    status: String(item.status || "queued"),
                    message: String(item.message || "Queued"),
                    directory: destinationDirectory,
                    ...(["transfer", "total", "progress", "download_transfer", "download_total", "download_speed", "download_eta",
                        "upload_transfer", "upload_total", "upload_speed", "upload_eta"].reduce((values, key) => {
                        if (item[key] !== undefined) values[key] = item[key];
                        return values;
                    }, {})),
                };
            };

            const ensureFoldersForQueueItems = async (entries) => {
                const folderPaths = new Set();
                for (const item of entries) {
                    const relativePath = String(item.relativePath || item.name || "");
                    const parts = relativePath.split("/").filter(Boolean);
                    parts.pop();
                    let currentPath = String(item.baseDirectory || directory).replace(/\\/g, "/").replace(/\/$/, "");
                    for (const part of parts) {
                        currentPath = `${currentPath}/${part}`;
                        folderPaths.add(currentPath);
                    }
                }

                if (!folderPaths.size) return;
                const treeResponse = await fetch(`${API_URL}/auth/tree`, {headers: {Authorization: `Bearer ${token}`}});
                if (!treeResponse.ok) throw new Error(`Could not load existing folders (${treeResponse.status})`);
                const tree = await treeResponse.json();
                const existingPaths = new Set((tree.directories || [])
                    .filter((folder) => !folder.is_deleted)
                    .map((folder) => String(folder.path || "").replace(/\\/g, "/").replace(/\/$/, "")));
                const orderedFolderPaths = Array.from(folderPaths).sort((a, b) => a.split("/").length - b.split("/").length);

                for (const folderPath of orderedFolderPaths) {
                    if (existingPaths.has(folderPath)) continue;
                    const parentPath = folderPath.slice(0, folderPath.lastIndexOf("/")) || "/";
                    const folderName = folderPath.slice(folderPath.lastIndexOf("/") + 1);
                    const params = new URLSearchParams({directory: parentPath, name: folderName});
                    const folderResponse = await fetch(`${API_URL}/auth/create-folder?${params.toString()}`, {
                        method: "POST", headers: {Authorization: `Bearer ${token}`},
                    });
                    if (!folderResponse.ok) {
                        let errorMessage = `Could not create folder ${folderName} (${folderResponse.status})`;
                        try {
                            const errorData = await folderResponse.json();
                            errorMessage = errorData.detail || errorMessage;
                        } catch {
                            // Keep the status message when no JSON response is available.
                        }
                        throw new Error(errorMessage);
                    }
                    existingPaths.add(folderPath);
                }
            };

            if (uploadMode === "file") await ensureFoldersForQueueItems(queueItems);

            const batchName = uploadMode === "link" ? "Link import" : "Upload queue";
            // File selections share one batch with every selected item. Link imports keep
            // their existing per-link task behavior.
            const createdTasks = [];
            const createBatch = async (taskName, items) => {
                const batchResponse = await fetch(`${API_URL}/auth/upload-batches`, {
                    method: "POST",
                    headers: {Authorization: `Bearer ${token}`, "Content-Type": "application/json"},
                    body: JSON.stringify({
                        name: taskName,
                        kind: uploadMode,
                        directory,
                        items,
                    }),
                });
                if (!batchResponse.ok) {
                    let detail = `Could not create upload task (${batchResponse.status})`;
                    try {
                        const payload = await batchResponse.json();
                        detail = payload.detail || detail;
                    } catch {
                        // Keep the HTTP status text if the response isn't JSON.
                    }
                    throw new Error(detail);
                }
                const batchPayload = await batchResponse.json();
                const createdBatchId = String(batchPayload.batch_id || "");
                if (!createdBatchId) throw new Error("The server did not return an upload task ID.");
                createdTasks.push({
                    batchId: createdBatchId,
                    transfer: {cancelToken: {cancelled: false, paused: false, pauseWaiters: []}, xhrs: new Set(), activeJobId: "", cancelledItemIndexes: new Set()},
                });
                // Publish the task to the tray immediately after the server accepts
                // it. Do not wait for the child worker or the tray's next polling tick.
                window.dispatchEvent(new CustomEvent("storelimitless:upload-batch-created", {
                    detail: {
                        jobId: createdBatchId,
                        name: taskName,
                        kind: uploadMode,
                        directory,
                        totalItems: items.length,
                        items: items.map((item) => ({
                            name: String(item.name || "Preparing upload"),
                            size: Math.max(0, Number(item.size) || 0),
                            directory: String(item.directory || directory),
                            status: "queued",
                            message: "Preparing upload",
                        })),
                    },
                }));
            };

            if (uploadMode === "file") {
                // One batch per file permits independent admission and cancellation.
                // Register in selection order, then run each admitted transfer without
                // waiting for a larger file ahead of it to finish.
                if (!window.__storeLimitlessUploadTransfers) window.__storeLimitlessUploadTransfers = new Map();
                const transfers = window.__storeLimitlessUploadTransfers;
                const workers = [];
                const directUploadApiUrl = await getDirectUploadApiUrl();
                if (modal) onClose?.(); else navigate(directoryToRoute(directory));
                for (const item of queueItems) {
                    const payload = batchItemPayload(item);
                    try {
                        await createBatch(item.name, [payload]);
                    } catch (error) {
                        console.error("Could not register file task:", item.name, error);
                        continue;
                    }
                    const task = createdTasks.at(-1);
                    const id = task.batchId;
                    const control = task.transfer.cancelToken;
                    transfers.set(id, task.transfer);
                    batchIds.push(id);
                    let childId = "";
                    const patchTask = async (body) => {
                        const response = await fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(id)}`, {
                            method: "PATCH",
                            headers: {Authorization: `Bearer ${token}`, "Content-Type": "application/json"},
                            body: JSON.stringify(body),
                        });
                        if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || "Could not update upload task");
                    };
                    const cancelled = () => control.cancelled || task.transfer.cancelledItemIndexes.has(0);
                    try {
                        if (cancelled()) throw new Error("Upload cancelled");
                        const response = await fetch(`${API_URL}/auth/upload`, {
                            method: "POST", headers: {
                                Authorization: `Bearer ${token}`, "X-File-Name": item.file.name,
                                "X-File-Size": String(item.file.size), "X-Upload-Batch-Id": id,
                                "X-Directory": payload.directory,
                            },
                        });
                        const result = await response.json().catch(() => ({}));
                        if (!response.ok || !result.job_id) throw new Error(result.detail || "Could not register upload");
                        childId = String(result.job_id);
                        task.transfer.activeJobId = childId;
                    } catch (error) {
                        await patchTask({status: cancelled() ? "cancelled" : "error",
                            message: String(error.message || error), items: [{...payload, status: cancelled() ? "cancelled" : "error"}]}).catch(() => {});
                        transfers.delete(id);
                        continue;
                    }
                    workers.push((async () => {
                        try {
                            while (true) {
                                if (cancelled()) throw new Error("Upload cancelled");
                                await waitWhilePaused(control);
                                const snapshot = window.__storeLimitlessUploadBatchesSnapshot || [];
                                const batch = snapshot.find((entry) => String(entry.batch_id) === id);
                                const state = batch?.items?.[0]?.status;
                                if (["error", "cancelled", "failed"].includes(state) || ["error", "cancelled"].includes(batch?.status)) {
                                    throw new Error(batch?.items?.[0]?.message || batch?.message || "Upload failed");
                                }
                                if (batch?.browser_ready) break;
                                await sleep(250);
                            }
                            await uploadFileInChunks(childId, item.file, directUploadApiUrl, control, task.transfer.xhrs, cancelled);
                            await waitForBatchItemCompletion({batchId: id, itemIndex: 0}, control);
                        } catch (error) {
                            const isCancelled = cancelled() || /cancelled/i.test(String(error.message || error));
                            if (!isCancelled) {
                                await fetch(`${API_URL}/auth/upload-jobs/${encodeURIComponent(childId)}/fail`, {
                                    method: "POST", headers: {Authorization: `Bearer ${token}`, "Content-Type": "application/json"},
                                    body: JSON.stringify({message: String(error.message || error).slice(0, 900)}),
                                }).catch(() => {});
                            } else {
                                await fetch(`${API_URL}/auth/upload-jobs/${encodeURIComponent(childId)}/cancel`, {
                                    method: "POST", headers: {Authorization: `Bearer ${token}`},
                                }).catch(() => {});
                            }
                            for (const xhr of task.transfer.xhrs) xhr.abort();
                        } finally {
                            transfers.delete(id);
                        }
                    })());
                }
                await Promise.allSettled(workers);
                return;
            }

            try {
                {
                    for (const item of queueItems) {
                        const taskName = queueItems.length === 1 ? batchName : item.name;
                        await createBatch(taskName, [item]);
                    }
                }
            } catch (error) {
                await Promise.all(createdTasks.map(({batchId: createdBatchId}) =>
                    fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(createdBatchId)}`, {
                        method: "DELETE",
                        headers: {Authorization: `Bearer ${token}`},
                    }).catch(() => null)
                ));
                throw error;
            }

            batchIds = createdTasks.map((task) => task.batchId);
            if (!batchIds.length) throw new Error("No upload tasks were created.");
            if (!window.__storeLimitlessUploadTransfers) window.__storeLimitlessUploadTransfers = new Map();
            for (const task of createdTasks) {
                window.__storeLimitlessUploadTransfers.set(task.batchId, task.transfer);
            }
            batchId = batchIds[0];
            batchTransfer = createdTasks[0].transfer;
            cancelToken = batchTransfer.cancelToken;
            if (uploadMode === "file") {
                isQueueRunner = true;
                sharedFileQueue = {
                    batchId,
                    transfer: batchTransfer,
                    items: queueItems,
                    token,
                    pendingAppends: 0,
                    accepting: true,
                };
                window.__storeLimitlessFileUploadQueue = sharedFileQueue;
            }

            /**
             * Publish the complete file queue and the active item's progress. Browser File
             * objects stay local; Redis stores safe metadata so every signed-in device can
             * display the shared queue and its current item.
             */
            const publishBatch = async (updates) => {
                if (!batchId) return;
                const batchUpdates = {...updates};
                // Do not let routine progress snapshots overwrite a pause requested
                // from the tray while the active chunk worker is waiting to resume.
                if (cancelToken.paused && batchUpdates.status === "uploading") {
                    batchUpdates.status = "paused";
                    batchUpdates.message = "Paused by you";
                }
                if (uploadMode === "file") {
                    const itemIndex = Math.max(0, Math.min(queueItems.length - 1,
                        Number.isInteger(Number(batchUpdates.item_index)) ? Number(batchUpdates.item_index) : activeQueueIndex));
                    if (Array.isArray(batchUpdates.items) && batchUpdates.items.length) {
                        if (batchUpdates.items.length === queueItems.length) {
                            batchUpdates.items.forEach((item, index) => {
                                queueItems[index] = {...queueItems[index], ...item};
                            });
                        } else {
                            queueItems[itemIndex] = {...queueItems[itemIndex], ...batchUpdates.items[0]};
                        }
                    }
                    if (queueItems[itemIndex]) {
                        const currentItem = queueItems[itemIndex];
                        if (batchUpdates.item_status != null) currentItem.status = String(batchUpdates.item_status);
                        if (batchUpdates.item_message != null) currentItem.message = String(batchUpdates.item_message);
                        if (batchUpdates.item_transfer != null) currentItem.transfer = Number(batchUpdates.item_transfer) || 0;
                        if (batchUpdates.item_total != null) currentItem.total = Number(batchUpdates.item_total) || 0;
                        if (batchUpdates.item_progress != null) currentItem.progress = Number(batchUpdates.item_progress) || 0;
                    }
                    const sparseProgressKeys = [
                        "item_index", "item_status", "item_transfer", "item_total", "item_progress", "item_message",
                    ];
                    const isSparseProgressUpdate = batchUpdates.item_transfer != null
                        && Object.keys(batchUpdates).every((key) => sparseProgressKeys.includes(key));

                    if (!isSparseProgressUpdate) {
                        batchUpdates.items = queueItems.map(batchItemPayload);
                        batchUpdates.total_items = queueItems.length;
                        batchUpdates.completed_items = queueItems.filter((item) => item.status === "completed").length;
                        if (batchUpdates.current_index == null) batchUpdates.current_index = activeQueueIndex;

                        delete batchUpdates.item_index;
                        delete batchUpdates.item_status;
                        delete batchUpdates.item_message;
                        delete batchUpdates.item_transfer;
                        delete batchUpdates.item_total;
                        delete batchUpdates.item_progress;
                    }
                } else {
                    // Link imports still use one tray task per submitted link.
                    if (batchUpdates.item_index != null) batchUpdates.item_index = 0;
                    if (batchUpdates.current_index != null) {
                        batchUpdates.current_index = batchUpdates.status === "completed" ? 1 : 0;
                    }
                    if (batchUpdates.completed_items != null) {
                        batchUpdates.completed_items = batchUpdates.item_status === "completed" || batchUpdates.status === "completed" ? 1 : 0;
                    }
                    if (Array.isArray(batchUpdates.items)) {
                        batchUpdates.items = [{
                            ...(queueItems[activeQueueIndex] || queueItems[0]),
                            ...(batchUpdates.items[0] || {}),
                        }];
                    }
                }
                const currentToken = localStorage.getItem("token");
                if (!currentToken) throw new Error("Your session has expired.");
                const patchController = new AbortController();
                const patchTimeoutId = window.setTimeout(() => patchController.abort(), 10000);
                let response;
                try {
                    response = await fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(batchId)}`, {
                        method: "PATCH",
                        headers: {Authorization: `Bearer ${currentToken}`, "Content-Type": "application/json"},
                        body: JSON.stringify(batchUpdates),
                        signal: patchController.signal,
                    });
                } catch (error) {
                    if (error?.name === "AbortError") {
                        throw new Error("The upload tray update timed out. The file transfer itself is not affected; retry the task if the queue does not resume.", {cause: error});
                    }
                    throw error;
                } finally {
                    window.clearTimeout(patchTimeoutId);
                }
                if (!response.ok) {
                    let detail = `Could not update upload task (${response.status})`;
                    try {
                        const payload = await response.json();
                        detail = payload.detail || detail;
                    } catch {
                        // Preserve the status code if the response is not JSON.
                    }
                    throw new Error(detail);
                }
                const result = await response.json().catch(() => ({}));
                if (result.status === "cancelled" && batchUpdates.status !== "cancelled") {
                    cancelToken.cancelled = true;
                    throw new Error("Upload task was cancelled.");
                }
                return result;
            };

            /**
             * Re-register an inspection failure if the backend restarted and lost the
             * transient Redis batch between preview and failure reporting. This keeps
             * the failure visible in the task tray instead of repeatedly PATCHing a
             * batch ID that no longer exists.
             */
            const publishInspectionFailure = async (message) => {
                try {
                    await publishBatch({status: "error", message});
                    return;
                } catch (publishError) {
                    if (!/upload task not found/i.test(String(publishError?.message || ""))) {
                        throw publishError;
                    }
                }

                const previousBatchId = batchId;
                const currentToken = localStorage.getItem("token");
                if (!currentToken) throw new Error("Your session has expired.");

                const response = await fetch(`${API_URL}/auth/upload-batches`, {
                    method: "POST",
                    headers: {Authorization: `Bearer ${currentToken}`, "Content-Type": "application/json"},
                    body: JSON.stringify({
                        name: batchName,
                        kind: uploadMode,
                        directory,
                        items: [queueItems[activeQueueIndex] || queueItems[0]],
                    }),
                });
                const payload = await response.json().catch(() => ({}));
                if (!response.ok) {
                    throw new Error(payload.detail || `Could not restore failed torrent task (${response.status}).`);
                }

                batchId = String(payload.batch_id || "");
                if (!batchId) throw new Error("The server did not return a replacement task ID.");
                batchIds[activeQueueIndex] = batchId;

                const transfers = window.__storeLimitlessUploadTransfers;
                transfers?.delete(previousBatchId);
                if (batchTransfer && transfers) transfers.set(batchId, batchTransfer);

                await publishBatch({status: "error", message});
            };

            // Only the first item is registered initially. Later items stay in the local
            // queue and replace the active tray item when their turn begins.
            if (modal) onClose?.(); else navigate(directoryToRoute(directory));

            if ((torrentLinks.length === 1 || httpDirectoryLinks.length === 1 || youtubePlaylistLinks.length === 1) && links.length === 1) {
                // Keep the existing single-torrent selection flow. Multi-link queues use
                // the frontend's sequential worker below, including torrent magnets.
                void (async () => {
                    try {
                        const isTorrentSelection = torrentLinks.length === 1;
                        const isPlaylistSelection = youtubePlaylistLinks.length === 1;
                        const sourceLink = isTorrentSelection ? torrentLinks[0] : isPlaylistSelection ? youtubePlaylistLinks[0] : httpDirectoryLinks[0];
                        const previewRoute = isTorrentSelection ? "torrent-preview" : isPlaylistSelection ? "youtube-playlist-preview" : "http-directory-preview";
                        const sourceLabel = isTorrentSelection ? "torrent" : isPlaylistSelection ? "YouTube playlist" : "HTTP directory";
                        await publishBatch({
                            status: "uploading",
                            message: `Inspecting ${sourceLabel}`,
                            current_name: `Inspecting ${sourceLabel}`,
                        });
                        const params = new URLSearchParams({link: sourceLink.value});
                        let response;
                        for (let attempt = 0; attempt < 3; attempt += 1) {
                            try {
                                response = await fetch(`${API_URL}/auth/${previewRoute}?${params.toString()}`, {
                                    headers: {Authorization: `Bearer ${token}`}, cache: "no-store",
                                });
                            } catch (error) {
                                if (attempt === 2) throw error;
                                await new Promise((resolve) => window.setTimeout(resolve, 1000 * (attempt + 1)));
                                continue;
                            }
                            if (![502, 503].includes(response.status) || attempt === 2) break;
                            await response.body?.cancel();
                            await new Promise((resolve) => window.setTimeout(resolve, 1000 * (attempt + 1)));
                        }
                        if (!response?.ok) {
                            let detail = `Could not inspect ${sourceLabel} (${response?.status || "network error"})`;
                            try {
                                const payload = await response.json();
                                detail = payload.detail || detail;
                            } catch {
                                // Keep the HTTP status message when the response is not JSON.
                            }
                            throw new Error(detail);
                        }
                        const preview = await response.json();
                        if (!Array.isArray(preview.files) || preview.files.length === 0) {
                            throw new Error(`${preview.name || sourceLabel} contains no selectable files.`);
                        }
                        const previews = [{
                            link: sourceLink.value,
                            queueIndex: sourceLink.index,
                            sourceType: isTorrentSelection ? "torrent" : isPlaylistSelection ? "youtube-playlist" : "http-directory",
                            name: String(preview.name || sourceLabel),
                            files: preview.files.map((item) => ({
                                index: Number(item.index),
                                path: String(item.path || item.name || ""),
                                name: String(item.name || item.path || "").split("/").pop(),
                                size: Number(item.size) || 0,
                                ...(isPlaylistSelection ? {video_id: String(item.video_id || ""), duration: Number(item.duration) || 0} : {}),
                            })),
                        }];
                        await publishBatch({
                            status: "queued",
                            message: `${sourceLabel} listing ready. Select files to begin.`,
                            current_name: "",
                            torrent_files: previews,
                            items: previews.map((source) => ({
                                name: source.name,
                                size: source.files.reduce((total, item) => total + item.size, 0),
                                status: "queued",
                                message: "Ready to select files",
                            })),
                        });
                    } catch (error) {
                        const message = error instanceof Error ? error.message : "Could not inspect torrent metadata.";
                        try {
                            await publishInspectionFailure(message);
                        } catch (publishError) {
                            console.error("Could not preserve failed torrent inspection task:", publishError);
                        }
                    } finally {
                        window.__storeLimitlessUploadTransfers?.delete(batchId);
                        uploadRunRef.current = false;
                    }
                })();
                return;
            }

            /** Create one child upload job, and fully finish it before starting the next item. */
            const createJob = async (selectedFile, selectedLink = "", destinationDirectory = directory, displayName = selectedFile?.name || selectedLink, itemNumber = 1) => {
                const isItemCancelled = () => uploadMode === "file"
                    && batchTransfer?.cancelledItemIndexes?.has(itemNumber - 1);
                await waitWhilePaused(cancelToken);
                if (cancelToken.cancelled) throw new Error("Upload task was cancelled.");
                if (isItemCancelled()) throw new Error("File upload was cancelled.");

                // Resolve the direct tunnel before creating a child job. If discovery
                // fails, no orphaned "Waiting for upload" child is left in Redis.
                const directUploadApiUrl = uploadMode === "file"
                    ? await getDirectUploadApiUrl()
                    : API_URL;
                let response;
                if (uploadMode === "file") {
                    response = await fetch(`${API_URL}/auth/upload`, {
                        method: "POST", headers: {
                            Authorization: `Bearer ${token}`,
                            "X-File-Name": selectedFile.name,
                            "X-File-Size": String(selectedFile.size),
                            "X-Upload-Batch-Id": batchId,
                            "X-Directory": destinationDirectory,
                        },
                    });
                } else {
                    const params = new URLSearchParams({
                        link: selectedLink, directory: destinationDirectory, batch_id: batchId
                    });
                    if (selectedLink.toLowerCase().startsWith("magnet:?")) {
                        const selectedIndexes = torrentSelections[selectedLink];
                        if (Array.isArray(selectedIndexes) && selectedIndexes.length) {
                            params.set("selected_files", JSON.stringify(selectedIndexes));
                        }
                    }
                    response = await fetch(`${API_URL}/auth/upload-link?${params.toString()}`, {
                        method: "POST", headers: {Authorization: `Bearer ${token}`},
                    });
                }

                if (!response.ok) {
                    let errorMessage = `Upload setup failed (${response.status})`;
                    try {
                        const errorData = await response.json();
                        errorMessage = errorData.detail || errorData.error || errorMessage;
                    } catch {
                        // Keep the HTTP status message when the response is not JSON.
                    }
                    throw new Error(`${selectedFile?.name ? `${selectedFile.name}: ` : ""}${errorMessage}`);
                }

                const jobResult = await response.json();
                const {job_id: jobId} = jobResult;
                if (!jobId) throw new Error("The server did not return an upload job ID.");
                const resolvedDisplayName = String(jobResult.file_name || displayName);
                if (isItemCancelled()) {
                    try {
                        await fetch(`${API_URL}/auth/upload-jobs/${encodeURIComponent(jobId)}/cancel`, {
                            method: "POST",
                            headers: {Authorization: `Bearer ${token}`},
                        });
                    } catch (cancelError) {
                        console.error("Could not cancel newly registered child upload:", cancelError);
                    }
                    throw new Error("File upload was cancelled.");
                }
                const isStoreLimitlessCopy = jobResult.import_type === "storelimitless-copy";
                batchTransfer.activeJobId = jobId;
                await publishBatch({
                    status: "uploading",
                    current_index: itemNumber - 1,
                    current_job_id: jobId,
                    current_name: resolvedDisplayName,
                    item_index: itemNumber - 1,
                    item_status: "uploading",
                    item_message: isStoreLimitlessCopy ? "Copying existing storage references" : "Uploading",
                    items: [{
                        ...(queueItems[itemNumber - 1] || {}),
                        name: resolvedDisplayName,
                        size: Math.max(0, Number(selectedFile?.size) || Number(jobResult.file_size) || Number(queueItems[itemNumber - 1]?.size) || 0),
                        status: "uploading",
                        message: isStoreLimitlessCopy ? "Copying existing storage references" : "Uploading",
                    }],
                    message: isStoreLimitlessCopy ? "Copying StoreLimitless file reference" : `Uploading ${itemNumber} of ${queueItems.length}`
                });
                if (uploadMode === "file") {
                    try {
                        await waitWhilePaused(batchTransfer);
                        await uploadFileInChunks(jobId, selectedFile, directUploadApiUrl, cancelToken, batchTransfer.xhrs, isItemCancelled);
                        await waitWhilePaused(batchTransfer);
                        if (cancelToken.cancelled) throw new Error("Upload task was cancelled.");
                        // Sending browser chunks is not enough: wait until remote storage
                        // confirms completion before the next queued file starts.
                        await waitForBatchItemCompletion({batchId, itemIndex: itemNumber - 1}, cancelToken);
                    } catch (error) {
                        const wasCancelled = cancelToken.cancelled || isItemCancelled() || /cancelled/i.test(error instanceof Error ? error.message : "");
                        if (!wasCancelled) {
                            const currentToken = localStorage.getItem("token");
                            if (currentToken) {
                                try {
                                    await fetch(`${API_URL}/auth/upload-jobs/${encodeURIComponent(jobId)}/fail`, {
                                        method: "POST", headers: {
                                            Authorization: `Bearer ${currentToken}`, "Content-Type": "application/json",
                                        }, body: JSON.stringify({message: error instanceof Error ? error.message : "Browser file transfer failed"}),
                                    });
                                } catch (reportError) {
                                    console.error("Could not publish upload failure to the account:", reportError);
                                }
                            }
                        }
                        throw error;
                    } finally {
                        batchTransfer.activeJobId = "";
                    }
                } else {
                    try {
                        await waitForBatchItemCompletion({batchId, itemIndex: itemNumber - 1}, cancelToken);
                    } finally {
                        batchTransfer.activeJobId = "";
                    }
                }
                return jobResult;
            };

            let successfulItems = 0;

            if (uploadMode === "file") {
                // Consume a growing shared queue. New file selections append to the same
                // array while this worker is active, so only this loop can start a file.
                let index = 0;
                while (true) {
                    if (index >= queueItems.length) {
                        if (sharedFileQueue && Number(sharedFileQueue.pendingAppends) > 0) {
                            await sleep(150);
                            continue;
                        }
                        if (sharedFileQueue) sharedFileQueue.accepting = false;
                        break;
                    }

                    activeQueueIndex = index;
                    batchId = batchIds[0];
                    batchTransfer = sharedFileQueue?.transfer || window.__storeLimitlessUploadTransfers?.get(batchId);
                    if (!batchTransfer) throw new Error("The shared upload queue is no longer available.");
                    cancelToken = batchTransfer.cancelToken;
                    const queueItem = queueItems[index];
                    const selectedFile = queueItem.file;
                    const relativePath = String(queueItem.relativePath || queueItem.name || selectedFile?.name || "Upload");
                    if (!selectedFile) {
                        queueItem.status = "error";
                        queueItem.message = "The browser file is no longer available";
                        index += 1;
                        continue;
                    }

                    if (batchTransfer.cancelledItemIndexes?.has(index)) {
                        queueItem.status = "cancelled";
                        queueItem.message = "Cancelled by you";
                        batchTransfer.cancelledItemIndexes.delete(index);
                        index += 1;
                        continue;
                    }

                    if (cancelToken.cancelled) {
                        queueItem.status = "cancelled";
                        queueItem.message = "Cancelled";
                        index += 1;
                        continue;
                    }

                    setQueueProgress({current: index + 1, total: queueItems.length});
                    const parts = relativePath.split("/").filter(Boolean);
                    parts.pop();
                    const baseDirectory = String(queueItem.baseDirectory || directory).replace(/\/$/, "");
                    const destinationDirectory = parts.length ? `${baseDirectory}/${parts.join("/")}` : baseDirectory;

                    try {
                        await publishBatch({
                            items: [{...queueItem, status: "uploading", message: "Queued in browser"}],
                            total_items: queueItems.length,
                            status: "uploading",
                            current_index: index,
                            current_job_id: "",
                            current_name: relativePath,
                            item_index: index,
                            item_status: "uploading",
                            item_message: "Uploading",
                            message: `Uploading ${index + 1} of ${queueItems.length}`,
                        });
                        // This single start update also commits the previous item's
                        // locally recorded completion, replacing a separate PATCH.
                        await createJob(
                            selectedFile,
                            "",
                            destinationDirectory,
                            relativePath,
                            index + 1
                        );
                        successfulItems += 1;

                        // Persist this file's terminal state before the worker advances.
                        // This prevents the next child's start update from making the prior
                        // row appear blank or leave it in its previous transient state.
                        const completedSize = Math.max(0, Number(selectedFile.size) || Number(queueItem.size) || 0);
                        queueItem.status = "completed";
                        queueItem.message = "Uploaded successfully";
                        queueItem.size = completedSize;
                        queueItem.transfer = completedSize;
                        queueItem.total = completedSize;
                        queueItem.progress = 100;
                        queueItem.download_transfer = completedSize;
                        queueItem.download_total = completedSize;
                        queueItem.upload_transfer = completedSize;
                        queueItem.upload_total = completedSize;

                        try {
                            await publishBatch({
                                status: "uploading",
                                current_index: index,
                                current_job_id: "",
                                current_name: relativePath,
                                item_index: index,
                                item_status: "completed",
                                item_message: "Uploaded successfully",
                                item_transfer: completedSize,
                                item_total: completedSize,
                                item_progress: 100,
                                message: `Completed ${successfulItems} of ${queueItems.length}`,
                            });
                        } catch (publishError) {
                            // The file is already committed in storage. Keep it locally
                            // completed; the next queue update (or final batch update)
                            // republishes the complete items array.
                            console.error("Could not immediately persist completed upload item:", publishError);
                        }

                        window.dispatchEvent(new CustomEvent("storelimitless:upload-file-completed", {
                            detail: {
                                batchId,
                                itemIndex: index,
                                fileName: relativePath,
                                directory: destinationDirectory,
                            },
                        }));
                    } catch (error) {
                        // A missing/unavailable tunnel registry prevents every file from
                        // reaching FastAPI. Stop the shared queue instead of failing each
                        // queued file one by one against the same unavailable route.
                        if (error?.queueFatal) throw error;
                        if (cancelToken.cancelled || batchTransfer.cancelledItemIndexes?.has(index) || /cancelled/i.test(error instanceof Error ? error.message : "")) {
                            queueItem.status = "cancelled";
                            queueItem.message = "Cancelled by you";
                            batchTransfer.cancelledItemIndexes?.delete(index);
                            index += 1;
                            continue;
                        }
                        const failureMessage = error instanceof Error ? error.message : "Upload failed";
                        try {
                            await publishBatch({
                                status: "uploading",
                                current_index: index + 1,
                                current_job_id: "",
                                current_name: "",
                                item_index: index,
                                item_status: "error",
                                item_message: failureMessage,
                                message: failureMessage,
                            });
                        } catch (publishError) {
                            if (cancelToken.cancelled || /cancelled/i.test(publishError instanceof Error ? publishError.message : "")) {
                                queueItem.status = "cancelled";
                                queueItem.message = "Cancelled";
                                index += 1;
                                continue;
                            }
                            throw publishError;
                        }
                    }
                    index += 1;
                }

                const hasFailures = queueItems.some((item) => item.status === "error");
                const wasCancelled = Boolean(cancelToken.cancelled);
                await publishBatch({
                    status: wasCancelled ? "cancelled" : hasFailures ? "error" : "completed",
                    items: queueItems,
                    total_items: queueItems.length,
                    current_index: queueItems.length,
                    current_job_id: "",
                    current_name: "",
                    completed_items: queueItems.filter((item) => item.status === "completed").length,
                    message: wasCancelled
                        ? "Upload queue cancelled"
                        : hasFailures
                            ? `Queue finished with errors · ${successfulItems} of ${queueItems.length} completed`
                            : `Upload queue completed · ${successfulItems} files uploaded`,
                });
            } else {
                for (const [index, selectedLink] of links.entries()) {
                    activeQueueIndex = index;
                    batchId = batchIds[index];
                    batchTransfer = window.__storeLimitlessUploadTransfers?.get(batchId);
                    if (!batchTransfer) throw new Error(`Upload task ${index + 1} is no longer available.`);
                    cancelToken = batchTransfer.cancelToken;
                    if (cancelToken.cancelled) continue;

                    setQueueProgress({current: index + 1, total: links.length});
                    try {
                        // Keep task startup inside this item's catch block as well.
                        await publishBatch({
                            items: [{...queueItems[index], name: selectedLink, status: "queued", message: "Queued in browser"}],
                            total_items: 1,
                            status: "uploading",
                            current_index: 0,
                            completed_items: 0,
                            current_job_id: "",
                            current_name: selectedLink,
                            item_index: 0,
                            item_status: "uploading",
                            item_message: "Queued in browser",
                            message: `Queued ${index + 1} of ${queueItems.length}`
                        });
                        const jobResult = await createJob(null, selectedLink, directory, selectedLink, index + 1);
                        successfulItems++;
                        const wasStoreLimitlessCopy = jobResult?.import_type === "storelimitless-copy";
                        const completedName = String(jobResult?.file_name || selectedLink);
                        await publishBatch({
                            status: "completed",
                            current_index: 1,
                            completed_items: 1,
                            current_job_id: "",
                            current_name: "",
                            item_index: 0,
                            item_status: "completed",
                            item_message: wasStoreLimitlessCopy ? "Copied existing storage references" : "Uploaded successfully",
                            items: [{
                                ...(queueItems[index] || {}),
                                name: completedName,
                                size: Math.max(0, Number(jobResult?.file_size) || 0),
                                status: "completed",
                                message: wasStoreLimitlessCopy ? "Copied existing storage references" : "Uploaded successfully",
                            }],
                            message: `Completed ${successfulItems} of ${queueItems.length}`
                        });
                    } catch (error) {
                        if (cancelToken.cancelled || /cancelled/i.test(error instanceof Error ? error.message : "")) {
                            // Cancelling one link import leaves following links queued.
                            continue;
                        }
                        const failureMessage = error instanceof Error ? error.message : "Import failed";
                        try {
                            await publishBatch({
                                status: "error",
                                current_index: 0,
                                completed_items: 0,
                                current_job_id: "",
                                current_name: "",
                                item_index: 0,
                                item_status: "error",
                                item_message: failureMessage,
                                message: failureMessage
                            });
                        } catch (publishError) {
                            if (cancelToken.cancelled || /cancelled/i.test(publishError instanceof Error ? publishError.message : "")) continue;
                            throw publishError;
                        }
                    }
                }
            }

            // Every item has already written its own terminal state. A cancelled
            // item is consumed by its own loop and does not cancel later queue items.
        } catch (error) {
            const detail = error instanceof Error ? error.message : "Upload task failed";
            const wasCancelled = Boolean(batchTransfer?.cancelToken.cancelled) || /cancelled/i.test(detail);
            if (batchTransfer && wasCancelled) batchTransfer.cancelToken.cancelled = true;
            if (batchIds.length) {
                const currentToken = localStorage.getItem("token");
                if (currentToken) {
                    const firstBatchIndex = uploadMode === "file" ? 0 : activeQueueIndex;
                    for (let index = firstBatchIndex; index < batchIds.length; index += 1) {
                        const taskId = batchIds[index];
                        const taskTransfer = window.__storeLimitlessUploadTransfers?.get(taskId);
                        // The file queue has one shared task; link queues retain their per-link tasks.
                        if (!isQueueRunner && wasCancelled && index > activeQueueIndex) continue;
                        if (!isQueueRunner && index > activeQueueIndex && taskTransfer?.cancelToken.cancelled) continue;
                        if (wasCancelled && taskTransfer) taskTransfer.cancelToken.cancelled = true;
                        try {
                            await fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(taskId)}`, {
                                method: "PATCH",
                                headers: {Authorization: `Bearer ${currentToken}`, "Content-Type": "application/json"},
                                body: JSON.stringify({
                                    status: wasCancelled ? "cancelled" : "error",
                                    current_job_id: "",
                                    current_name: "",
                                    message: isQueueRunner
                                        ? (wasCancelled ? "Upload queue cancelled" : detail)
                                        : index === activeQueueIndex
                                            ? (wasCancelled ? "Upload task cancelled" : detail)
                                            : "Not started because an earlier queue step failed",
                                }),
                            });
                        } catch (publishError) {
                            console.error("Could not publish terminal upload task status:", publishError);
                        }
                    }
                }
            } else {
                setMessage(detail);
                setStatus("error");
            }
            if (!wasCancelled) console.error("Upload task failed:", error);
        } finally {
            const transfers = window.__storeLimitlessUploadTransfers;
            for (const taskId of batchIds) {
                const transfer = transfers?.get(taskId);
                if (transfer?.cancelToken) {
                    transfer.cancelToken.paused = false;
                    notifyPauseWaiters(transfer.cancelToken);
                }
                if (transfers?.has(taskId)) transfers.delete(taskId);
            }
            if (isQueueRunner && sharedFileQueue) {
                sharedFileQueue.accepting = false;
                if (window.__storeLimitlessFileUploadQueue === sharedFileQueue) {
                    delete window.__storeLimitlessFileUploadQueue;
                }
            }
            uploadRunRef.current = false;
        }
    };

    // ==========================================
    // HANDLE DRAG AND DROP
    // ==========================================
    /**
     * Add dropped files unless an upload is already being configured.
     * @param {import("react").DragEvent<HTMLLabelElement>} event
     * @returns {void}
     */
    const handleDrop = async (event) => {
        event.preventDefault();

        setDragOver(false);

        if (status === "uploading" || uploadMode !== "file") return;

        try {
            const droppedFiles = await getFilesFromDrop(event.dataTransfer);
            if (droppedFiles.length) setFiles((current) => sortUploadFiles([...current, ...droppedFiles]));
        } catch (error) {
            setMessage(error instanceof Error ? error.message : "Could not read the dropped files or folders.");
            setStatus("error");
        }
    };

    // Choose a folder through the File System Access API when available.
    // Unlike <input webkitdirectory>, this avoids Chromium's extra "Upload N files"
    // confirmation while keeping the folder picker and preserving relative paths.
    const handleChooseFolder = async () => {
        if (status === "uploading") return;

        // Android WebView delegates folder selection to the Storage Access Framework.
        // The native bridge marks the next file-input request as a folder request.
        if (window.AndroidTransfers?.prepareFolderPicker) {
            try {
                window.AndroidTransfers.prepareFolderPicker();
                document.getElementById("folder-input-fallback")?.click();
                return;
            } catch (error) {
                setMessage(error instanceof Error ? error.message : "Could not open the Android folder picker.");
                setStatus("error");
                return;
            }
        }

        if (typeof window.showDirectoryPicker !== "function") {
            document.getElementById("folder-input-fallback")?.click();
            return;
        }

        try {
            const directoryHandle = await window.showDirectoryPicker({mode: "read"});
            const selectedFiles = [];

            const walkDirectory = async (handle, parentPath = "") => {
                for await (const entry of handle.values()) {
                    const relativePath = parentPath ? `${parentPath}/${entry.name}` : entry.name;
                    if (entry.kind === "directory") {
                        await walkDirectory(entry, relativePath);
                    } else if (entry.kind === "file") {
                        const file = await entry.getFile();
                        Object.defineProperty(file, "webkitRelativePath", {value: relativePath});
                        selectedFiles.push(file);
                    }
                }
            };

            await walkDirectory(directoryHandle);
            if (selectedFiles.length) {
                setFiles((current) => sortUploadFiles([...current, ...selectedFiles]));
            } else {
                setMessage("The selected folder contains no files.");
                setStatus("error");
            }
        } catch (error) {
            if (error?.name === "AbortError") return;
            setMessage(error instanceof Error ? error.message : "Could not read the selected folder.");
            setStatus("error");
        }
    };

    // ==========================================
    // CHECK IF UPLOAD BUTTON SHOULD BE DISABLED
    // ==========================================
    const isUploadDisabled = (status === "uploading" || (uploadMode === "file" && files.length === 0) || (uploadMode === "link" && links.length !== 1));

    // Keep the latest state available to the one-time global keyboard listener.
    keyboardActionsRef.current = {isUploadDisabled, directory, navigate, modal, onClose};

    useEffect(() => {
        const handleKeyboardShortcuts = (event) => {
            if (event.altKey || event.ctrlKey || event.metaKey) return;

            const target = event.target;
            const isEditingText = target instanceof HTMLElement && (target.isContentEditable || (target instanceof HTMLInputElement && target.type !== "file") || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement);
            const {
                isUploadDisabled: uploadDisabled, directory: currentDirectory, navigate: goTo, modal: isModal, onClose: closeModal
            } = keyboardActionsRef.current;

            if (event.key === "Escape") {
                event.preventDefault();
                if (isModal) {
                    event.stopPropagation();
                    closeModal?.();
                } else {
                    goTo(directoryToRoute(currentDirectory));
                }
                return;
            }

            if (event.key === "Backspace") {
                if (isEditingText) return;

                event.preventDefault();
                goTo(directoryToRoute(currentDirectory));
                return;
            }

            if (event.key === "Enter") {
                // A newline is needed when pasting or typing multiple links in the textarea.
                if (target instanceof HTMLTextAreaElement) return;

                // Prevent key repeat from starting the same upload more than once.
                event.preventDefault();
                if (event.repeat || uploadDisabled) return;
                uploadButtonRef.current?.click();
            }
        };

        document.addEventListener("keydown", handleKeyboardShortcuts);
        return () => document.removeEventListener("keydown", handleKeyboardShortcuts);
    }, []);

    return (<div
        data-upload-dialog={modal ? "true" : undefined}
        role={modal ? "dialog" : undefined}
        aria-modal={modal ? "true" : undefined}
        aria-label={modal ? "Upload files" : undefined}
        className={modal ? "fixed inset-0 z-[230] flex items-center justify-center bg-black/65 px-4 py-6 backdrop-blur-sm" : "min-h-screen bg-[#171717] text-[#fafafa] flex flex-col"}
        onMouseDown={modal ? (event) => {
            if (event.target === event.currentTarget && status !== "uploading") onClose?.();
        } : undefined}
        style={{fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"}}
    >
        <div
            className={modal ? "max-h-[92vh] w-full max-w-[640px] overflow-y-auto rounded-xl border border-[#343434] bg-[#171717] text-[#fafafa] shadow-2xl" : "min-h-screen flex flex-col"}
            onClick={modal ? (event) => event.stopPropagation() : undefined}
        >
            {/* ==========================================
                TOP BAR
            ========================================== */}
            {!modal && (<header className="h-14 border-b border-[#2e2e2e] bg-[#171717] flex items-center px-6 gap-4">
                <div className="flex items-center gap-2.5">
                    <div className="w-7 h-7 rounded-md bg-[#3ecf8e] flex items-center justify-center">
                        <span
                            className="material-symbols-outlined text-[#0f0f0f] text-[18px]"
                            style={{fontVariationSettings: "'FILL' 1"}}
                        >
                            cloud
                        </span>
                    </div>
                    <span className="text-sm font-medium tracking-tight">StoreLimitless</span>
                </div>
            </header>)}
            {modal && (<header className="flex items-center justify-between border-b border-[#2e2e2e] px-5 py-4">
                <div className="flex items-center gap-3">
                    <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-[#3ecf8e]/20 bg-[#3ecf8e]/10 text-[#3ecf8e]">
                        <span className="material-symbols-outlined text-[20px]" aria-hidden="true">cloud_upload</span>
                    </div>
                    <div>
                        <h2 className="text-sm font-medium text-[#fafafa]">Upload files</h2>
                        <p className="mt-0.5 text-xs text-[#898989]">Destination: {directory === "/home" ? "home" : directory.split("/").filter(Boolean).join(" / ")}</p>
                    </div>
                </div>
                <button type="button" onClick={() => {
                    if (status !== "uploading") onClose?.();
                }} aria-label="Close upload dialog"
                        disabled={status === "uploading"}
                        className="flex items-center gap-2 rounded-md border border-[#363636] px-2.5 py-1.5 text-xs text-[#b4b4b4] transition-colors hover:bg-[#2a2a2a] hover:text-[#fafafa] disabled:cursor-not-allowed disabled:opacity-50">
                    Close
                    <span className="material-symbols-outlined text-[17px]" aria-hidden="true">close</span>
                </button>
            </header>)}

            {/* ==========================================
                MAIN CONTENT
            ========================================== */}
            <div className={modal ? "px-5 py-5 sm:px-6" : "flex-1 flex items-center justify-center px-4 py-12"}>
                <div className={modal ? "w-full" : "w-full max-w-[480px]"}>
                    <h1 className="text-2xl font-medium tracking-tight text-[#fafafa] mb-2">
                        {modal ? "Choose files or links" : "Upload File"}
                    </h1>
                    <p className="text-sm text-[#898989] mb-8">
                        Choose how you want to upload your file.
                    </p>                    {/* ==========================================
                    SELECT UPLOAD METHOD
                ========================================== */}
                    <div className="mb-6">
                        <p className={labelClass}>
                            Upload method
                        </p>
                        <div className="flex gap-3">

                            {/* LOCAL FILE */}
                            <button
                                type="button"
                                disabled={status === "uploading"}
                                onClick={() => {
                                    setUploadMode("file");
                                    setStatus("idle");
                                }}
                                className={`${optionBase} flex-1 ${uploadMode === "file" ? optionOn : optionOff}`}
                            >
                            <span className={`material-symbols-outlined text-[18px] ${uploadMode === "file" ? "text-[#3ecf8e]" : ""}`}>
                                upload_file
                            </span>
                                Upload File
                            </button>

                            {/* LINK */}
                            <button
                                type="button"
                                disabled={status === "uploading"}
                                onClick={() => {
                                    setUploadMode("link");
                                    setStatus("idle");
                                }}
                                className={`${optionBase} flex-1 ${uploadMode === "link" ? optionOn : optionOff}`}
                            >
                            <span className={`material-symbols-outlined text-[18px] ${uploadMode === "link" ? "text-[#3ecf8e]" : ""}`}>
                                add_link
                            </span>
                                Link
                            </button>
                        </div>
                    </div>

                    {/* ==========================================
                    LOCAL FILE UPLOAD
                ========================================== */}
                    {uploadMode === "file" && (<div className="mb-6">
                        <p className={labelClass}>Files</p>
                        <label
                            htmlFor="file-input"
                            onDragOver={(event) => {
                                event.preventDefault();
                                if (status !== "uploading") setDragOver(true);
                            }}
                            onDragLeave={() => setDragOver(false)}
                            onDrop={handleDrop}
                            className={["flex flex-col items-center justify-center w-full min-h-40 rounded-lg", "border border-dashed cursor-pointer transition-colors", dragOver ? "border-[#3ecf8e] bg-[#3ecf8e]/5" : files.length ? "border-[#3ecf8e]/40 bg-[#1f1f1f]" : "border-[#363636] bg-[#1f1f1f] hover:border-[#4d4d4d] hover:bg-[#232323]", status === "uploading" ? "opacity-60 cursor-not-allowed" : "",].join(" ")}
                        >
                        <span className={`material-symbols-outlined text-[36px] mb-2 ${files.length ? "text-[#3ecf8e]" : "text-[#4d4d4d]"}`}>
                            {files.length ? "library_add_check" : "cloud_upload"}
                        </span>
                            <div className="text-center px-4 py-2">
                                <p className="text-sm text-[#898989]">
                                    Drop files or folders here, or <span
                                    className="text-[#fafafa] underline underline-offset-4 decoration-[#4d4d4d]">browse</span>
                                </p>
                                <p className="text-xs text-[#707070] mt-1">Select files, choose a folder with nested files, or drop files and folders
                                    here.</p>
                            </div>
                            <input
                                id="file-input"
                                type="file"
                                multiple
                                className="hidden"
                                disabled={status === "uploading"}
                                onChange={(event) => {
                                    const selectedFiles = Array.from(event.target.files || []);
                                    if (selectedFiles.length) setFiles((current) => sortUploadFiles([...current, ...selectedFiles]));
                                    event.target.value = "";
                                }}
                            />
                        </label>
                        <div className="mt-3 flex flex-wrap items-center gap-3">
                            <button type="button" onClick={handleChooseFolder} disabled={status === "uploading"}
                                    className="inline-flex cursor-pointer items-center gap-2 rounded-md border border-[#363636] px-3 py-2 text-xs text-[#b4b4b4] transition-colors hover:border-[#4d4d4d] hover:text-[#fafafa] disabled:opacity-50">
                                <span className="material-symbols-outlined text-[17px]" aria-hidden="true">folder_open</span>
                                Choose folder
                            </button>
                            <input
                                id="folder-input-fallback"
                                type="file"
                                multiple
                                webkitdirectory=""
                                directory=""
                                className="hidden"
                                disabled={status === "uploading"}
                                onChange={(event) => {
                                    const selectedFiles = applyNativeFolderPaths(Array.from(event.target.files || []));
                                    if (selectedFiles.length) setFiles((current) => sortUploadFiles([...current, ...selectedFiles]));
                                    event.target.value = "";
                                }}
                            />
                            <p className="text-xs text-[#707070]">Nested folders are recreated during upload.</p>
                        </div>
                        {files.length > 0 && (<div className="mt-3 rounded-lg border border-[#2e2e2e] bg-[#1f1f1f] divide-y divide-[#2e2e2e]">
                            <div className="flex items-center justify-between px-3 py-2 text-xs text-[#898989]">
                                <span>{files.length} file{files.length === 1 ? "" : "s"} selected</span>
                                <button type="button" disabled={status === "uploading"} onClick={() => setFiles([])}
                                        className="text-[#898989] hover:text-[#ff6369] disabled:opacity-50">Clear all
                                </button>
                            </div>
                            <div className="max-h-48 overflow-y-auto">
                                {files.map((selectedFile, index) => (
                                    <div key={`${selectedFile.name}-${selectedFile.size}-${selectedFile.lastModified}-${index}`}
                                         className="flex items-center gap-3 px-3 py-2.5">
                                        <span className="material-symbols-outlined text-[18px] text-[#898989]">draft</span>
                                        <div className="min-w-0 flex-1">
                                            <p className="truncate text-sm text-[#fafafa]"
                                               title={getUploadRelativePath(selectedFile)}>{getUploadRelativePath(selectedFile)}</p>
                                            <p className="text-xs text-[#898989]">{formatFileSize(selectedFile.size)}</p>
                                        </div>
                                        <button type="button" disabled={status === "uploading"}
                                                onClick={() => setFiles((current) => current.filter((_, fileIndex) => fileIndex !== index))}
                                                aria-label={`Remove ${selectedFile.name}`} title="Remove file"
                                                className="rounded p-1 text-[#898989] hover:bg-white/5 hover:text-[#ff6369] disabled:opacity-50">
                                            <span className="material-symbols-outlined text-[18px]">close</span>
                                        </button>
                                    </div>))}
                            </div>
                        </div>)}
                    </div>)}

                    {/* ==========================================
                    LINK INPUT
                ========================================== */}
                    {uploadMode === "link" && (<div className="mb-6">
                        <p className={labelClass}>
                            File link
                        </p>
                        <div className="bg-[#1f1f1f] border border-[#2e2e2e] rounded-lg p-4">
                            <div className="flex items-center gap-3 mb-4">
                                <div className="w-9 h-9 rounded-md border border-[#363636] bg-[#242424] flex items-center justify-center">
                                <span className="material-symbols-outlined text-[18px] text-[#898989]">
                                    link
                                </span>
                                </div>
                                <div>
                                    <p className="text-sm text-[#fafafa]">
                                        Import from Link
                                    </p>
                                    <p className="text-xs text-[#898989]">
                                        Paste one URL or torrent magnet. Submit additional links separately.
                                    </p>
                                </div>
                            </div>

                            {/* LINK INPUT */}
                            <div className="relative">
                            <span className="material-symbols-outlined absolute left-3 top-3 text-[18px] text-[#707070]">
                                link
                            </span>
                                <textarea
                                    rows={3}
                                    autoComplete="off"
                                    spellCheck={false}
                                    value={link}
                                    disabled={status === "uploading"}
                                    onChange={(event) => {
                                        setLink(event.target.value);
                                        setMessage("");
                                        setStatus("idle");
                                        setTorrentSelectionQueue([]);
                                        setTorrentSelectionIndex(0);
                                        setTorrentSelections({});
                                        setTorrentSelectionReady(false);
                                        setTorrentSelectionModal(false);
                                    }}
                                    placeholder="Paste one HTTP(S) URL or torrent magnet"
                                    aria-label="Link to import"
                                    className={["w-full min-h-[88px] resize-y rounded-md border border-[#363636]", "bg-white/[0.026] pl-10 pr-3 py-2 text-sm text-[#fafafa]", "placeholder:text-[#707070] outline-none transition-colors", "focus:border-[#707070] focus:ring-2 focus:ring-[#4d4d4d]/50", "disabled:opacity-60",].join(" ")}
                                />
                            </div>

                            {/* LINK DETECTED */}
                            {links.length > 0 && (<div className="mt-3 flex items-center gap-1.5 text-[#3ecf8e]">
                                <span className="material-symbols-outlined text-[16px]" aria-hidden="true">check_circle</span>
                                <p className="text-xs">{links.length === 1 ? "Link ready to import" : "Only one link per submission"}</p>
                            </div>)}
                            <p className="mt-3 text-xs leading-relaxed text-[#707070]">
                                Each confirmed link uses one disk-space reservation. Select the files when prompted for a torrent, HTTP directory or YouTube playlist. Smaller jobs may start while larger ones wait for server space. StoreLimitless shares from this database reuse existing storage parts.
                            </p>
                        </div>
                    </div>)}

                    {/* ==========================================
                    UPLOAD BUTTON
                ========================================== */}
                    <button
                        ref={uploadButtonRef}
                        type="button"
                        onClick={handleUpload}
                        disabled={isUploadDisabled || torrentPreviewLoading}
                        className={["w-full h-[38px] flex items-center justify-center gap-2 rounded-md border", "border-[#3ecf8e]/40 bg-[#006239] text-sm text-[#fafafa] transition-colors", "hover:border-[#3ecf8e]/70 hover:bg-[#007a46] disabled:opacity-50", "disabled:cursor-not-allowed",].join(" ")}
                    >
                        {torrentPreviewLoading ? (<>Inspecting torrent files...</>) : status === "uploading" ? (<>
                        <span className="material-symbols-outlined text-[16px] animate-spin">
                            autorenew
                        </span>
                            {uploadMode === "link" ? `Importing ${queueProgress.current} of ${queueProgress.total}...` : `Uploading ${queueProgress.current} of ${queueProgress.total}...`}
                        </>) : (<>
                        <span className="material-symbols-outlined text-[16px]">
                            cloud_upload
                        </span>
                            {uploadMode === "link" ? (torrentSelectionReady ? "Start importing" : `Import ${links.length} link${links.length === 1 ? "" : "s"}`) : `Upload ${files.length} File${files.length === 1 ? "" : "s"}`}
                        </>)}
                    </button>

                    {status === "error" && (<p role="alert" className="mt-3 text-sm text-[#ff6369]">
                        {message || "Upload setup failed. Please try again."}
                    </p>)}
                </div>
            </div>
        </div>
        {torrentSelectionModal && torrentSelectionQueue[torrentSelectionIndex] && (() => {
            const currentTorrent = torrentSelectionQueue[torrentSelectionIndex];
            const selectedSet = new Set(currentTorrent.selected);
            const totalSize = currentTorrent.files.reduce((total, item) => selectedSet.has(Number(item.index)) ? total + Number(item.size || 0) : total, 0);
            const formatTorrentBytes = (bytes) => {
                if (bytes < 1000) return `${bytes} B`;
                const units = ["KB", "MB", "GB", "TB"];
                let value = bytes;
                let unit = -1;
                do {
                    value /= 1000;
                    unit++;
                } while (value >= 1000 && unit < units.length - 1);
                return `${value.toFixed(1)} ${units[unit]}`;
            };
            const updateSelected = (fileIndex, checked) => {
                setTorrentSelectionQueue((current) => current.map((torrent, index) => index !== torrentSelectionIndex ? torrent : ({
                    ...torrent,
                    selected: checked ? [...new Set([...torrent.selected, Number(fileIndex)])] : torrent.selected.filter((value) => value !== Number(fileIndex)),
                })));
            };
            const continueSelection = () => {
                if (currentTorrent.selected.length === 0) return;
                setTorrentSelections((current) => ({...current, [currentTorrent.link]: currentTorrent.selected}));
                if (torrentSelectionIndex + 1 < torrentSelectionQueue.length) {
                    setTorrentSelectionIndex((current) => current + 1);
                } else {
                    setTorrentSelectionReady(true);
                    setTorrentSelectionModal(false);
                    setMessage("Torrent file selections saved. Start the import to continue.");
                    setStatus("idle");
                }
            };
            return (<div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4">
                <section role="dialog" aria-modal="true" aria-labelledby="torrent-selection-title"
                         className="w-full max-w-2xl overflow-hidden rounded-xl border border-[#363636] bg-[#1c1c1c] shadow-2xl">
                    <header className="flex items-start justify-between border-b border-[#2e2e2e] px-5 py-4">
                        <div className="min-w-0">
                            <p className="text-xs text-[#3ecf8e]">Torrent {torrentSelectionIndex + 1} of {torrentSelectionQueue.length}</p>
                            <h2 id="torrent-selection-title" className="mt-1 truncate text-lg font-medium text-[#fafafa]">{currentTorrent.name}</h2>
                            <p className="mt-1 text-xs text-[#898989]">All files are selected by default. Deselect anything you do not want
                                imported.</p>
                        </div>
                        <button type="button" onClick={() => setTorrentSelectionModal(false)} aria-label="Close torrent selection"
                                className="rounded-md p-1 text-[#898989] hover:bg-white/5 hover:text-white">
                            <span className="material-symbols-outlined">close</span>
                        </button>
                    </header>
                    <div className="flex items-center justify-between border-b border-[#2e2e2e] px-5 py-3 text-xs text-[#898989]">
                        <span>{currentTorrent.selected.length} of {currentTorrent.files.length} files selected</span>
                        <span>{formatTorrentBytes(totalSize)}</span>
                    </div>
                    <div className="max-h-[55vh] overflow-y-auto divide-y divide-[#292929]">
                        {currentTorrent.files.map((item) => {
                            const checked = selectedSet.has(Number(item.index));
                            return (<label key={item.index} className="flex cursor-pointer items-center gap-3 px-5 py-3 hover:bg-white/[0.025]">
                                <input type="checkbox" checked={checked} onChange={(event) => updateSelected(item.index, event.target.checked)}
                                       className="h-4 w-4 accent-[#3ecf8e]"/>
                                <span className="material-symbols-outlined text-[18px] text-[#898989]">draft</span>
                                <span className="min-w-0 flex-1 break-words text-sm text-[#e5e5e5]">{item.path}</span>
                                <span className="shrink-0 text-xs text-[#898989]">{formatTorrentBytes(Number(item.size || 0))}</span>
                            </label>);
                        })}
                    </div>
                    <footer className="flex items-center justify-between gap-3 border-t border-[#2e2e2e] px-5 py-4">
                        <button type="button" onClick={() => {
                            setTorrentSelectionQueue([]);
                            setTorrentSelectionIndex(0);
                            setTorrentSelections({});
                            setTorrentSelectionReady(false);
                            setTorrentSelectionModal(false);
                        }} className="rounded-md border border-[#363636] px-3 py-2 text-sm text-[#b4b4b4] hover:bg-white/5">Cancel
                        </button>
                        <button type="button" disabled={!currentTorrent.selected.length} onClick={continueSelection}
                                className="rounded-md border border-[#3ecf8e]/40 bg-[#006239] px-4 py-2 text-sm text-white hover:bg-[#007a46] disabled:cursor-not-allowed disabled:opacity-50">
                            {torrentSelectionIndex + 1 < torrentSelectionQueue.length ? "Next torrent" : "Save selections"}
                        </button>
                    </footer>
                </section>
            </div>);
        })()}
    </div>);
}
