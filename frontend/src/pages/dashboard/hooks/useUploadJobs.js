import {useEffect, useRef, useState} from "react";
import {API_URL} from "../constants.js";
import {endAuthSession, getToken} from "../utils.js";

const ACTIVE_POLL_INTERVAL_MS = 500;
const IDLE_POLL_INTERVAL_MS = 5000;
const MAX_FAILURE_POLL_INTERVAL_MS = 30000;

/** Polls account-scoped batch tasks and retains terminal results until the user dismisses them. */
export default function useUploadJobs(refreshDirectory, enabled = true) {
    const [uploadJobs, setUploadJobs] = useState([]);
    const [connectionUnavailable, setConnectionUnavailable] = useState(false);
    const [, refreshNetworkState] = useState(0);
    const [metricClock, setMetricClock] = useState(() => Date.now());
    useEffect(() => {
        if (!enabled || !connectionUnavailable) return undefined;
        const tick = () => setMetricClock(Date.now());
        tick();
        const interval = window.setInterval(tick, 1000);
        return () => window.clearInterval(interval);
    }, [enabled, connectionUnavailable]);
    const refreshedTerminalIds = useRef(new Set());
    const hasActiveUploads = useRef(false);
    const refreshDirectoryRef = useRef(refreshDirectory);
    refreshDirectoryRef.current = refreshDirectory;

    useEffect(() => {
        // Dashboard pages remain mounted in the background so their upload workers
        // survive navigation. Only the visible dashboard or standalone tray should
        // own the shared batch poller; otherwise both pages poll the same account.
        if (!enabled) return undefined;

        let cancelled = false;
        let polling = false;
        let pollAgain = false;
        let pollTimer = null;
        // Android keeps the WebView's selected File handles alive while its user-
        // initiated transfer job / foreground service is active. begin/finish are
        // idempotent native state transitions, not per-file reference counts.
        let nativeTransferActive = false;
        let nativeTransferStateKnown = false;
        const syncNativeTransferState = (active) => {
            const bridge = window.AndroidTransfers;
            if (!bridge) return;
            const next = Boolean(active);
            if (next === nativeTransferActive && nativeTransferStateKnown) return;
            try {
                if (next) bridge.beginTransfer();
                else bridge.finishTransfer();
                nativeTransferActive = next;
                nativeTransferStateKnown = true;
            } catch (error) {
                nativeTransferStateKnown = false;
                console.warn("Could not update Android transfer lifecycle:", error);
            }
        };

        // Keep active polling at no more than two requests per second, even when
        // focus/online/optimistic events request an immediate refresh.
        let nextPollAllowedAt = 0;
        let pollFailures = 0;
        const deferFailedPoll = (error) => {
            pollFailures += 1;
            setConnectionUnavailable(true);
            const delay = Math.min(MAX_FAILURE_POLL_INTERVAL_MS, 1000 * 2 ** Math.min(pollFailures, 5));
            nextPollAllowedAt = Math.max(nextPollAllowedAt, Date.now() + delay);
            // Preserve the last server snapshot; a connection failure does not
            // establish that a transfer stopped or was cancelled.
            if (pollFailures === 1) console.warn("Upload status connection interrupted; retrying:", error);
        };

        const handleOptimisticBatch = (event) => {
            const batch = event.detail;
            if (!batch?.jobId) return;
            const optimistic = {
                ...batch,
                jobId: String(batch.jobId),
                status: batch.localFailure ? "error" : "queued",
                message: batch.localFailure ? String(batch.message || "Could not register file") : "Preparing upload",
                paused: false,
                progress: 0,
                transfer: 0,
                total: 0,
                downloadTransfer: 0,
                downloadTotal: 0,
                downloadActive: !batch.localFailure && batch.kind === "link",
                uploadTransfer: 0,
                uploadTotal: 0,
                downloadSpeed: 0,
                uploadSpeed: 0,
                createdAt: Date.now(),
            };
            setUploadJobs((current) => current.some((job) => job.jobId === optimistic.jobId)
                ? current
                : [optimistic, ...current]);
            hasActiveUploads.current = true;
            syncNativeTransferState(true);
            scheduleNextPoll(true);
        };

        const scheduleNextPoll = (immediate = false) => {
            if (cancelled) return;
            if (pollTimer !== null) {
                window.clearTimeout(pollTimer);
                pollTimer = null;
            }

            // Idle tabs do not need to query Redis while hidden. Active tabs keep
            // polling in the background so a cancellation made on another device
            // can still stop an in-progress transfer.
            if (document.visibilityState !== "visible" && !hasActiveUploads.current) return;

            const requestedDelay = immediate
                ? 0
                : hasActiveUploads.current
                    ? ACTIVE_POLL_INTERVAL_MS
                    : IDLE_POLL_INTERVAL_MS;
            const minimumWait = Math.max(0, nextPollAllowedAt - Date.now());
            pollTimer = window.setTimeout(refreshUploadBatches, Math.max(requestedDelay, minimumWait));
        };

        const authenticatedFetch = async (url, options = {}) => {
            const token = getToken();
            if (!token) return null;

            // A stalled tunnel/proxy response must not leave the single-flight
            // polling guard locked forever. This is only the status request, not
            // the underlying upload, so aborting it never cancels the transfer.
            const controller = new AbortController();
            const timeoutId = window.setTimeout(() => controller.abort(), 10000);
            try {
                return await fetch(url, {
                    ...options,
                    headers: {...(options.headers || {}), Authorization: `Bearer ${token}`},
                    signal: controller.signal,
                    cache: "no-store",
                });
            } finally {
                window.clearTimeout(timeoutId);
            }
        };

        const requestImmediateRefresh = () => {
            if (cancelled) return;
            if (polling) {
                pollAgain = true;
                return;
            }
            scheduleNextPoll(true);
        };

        const handleVisibilityChange = () => {
            if (document.visibilityState === "visible") {
                requestImmediateRefresh();
            } else if (!hasActiveUploads.current && pollTimer !== null) {
                window.clearTimeout(pollTimer);
                pollTimer = null;
            }
        };

        const refreshUploadBatches = async () => {
            if (cancelled) return;
            if (polling) {
                pollAgain = true;
                return;
            }
            polling = true;
            nextPollAllowedAt = Date.now() + ACTIVE_POLL_INTERVAL_MS;
            try {
                const requestedToken = getToken();
                const response = await authenticatedFetch(`${API_URL}/auth/upload-batches`);
                if (cancelled || requestedToken !== getToken()) return;
                if (!response) {
                    hasActiveUploads.current = false;
                    syncNativeTransferState(false);
                    if (!cancelled) setUploadJobs([]);
                    return;
                }
                if (response.status === 401) {
                    // Drop an expired/revoked token so the dashboard stops polling
                    // with credentials the API has already rejected.
                    if (requestedToken) endAuthSession(requestedToken);
                    hasActiveUploads.current = false;
                    syncNativeTransferState(false);
                    if (!cancelled) setUploadJobs([]);
                    return;
                }
                if (response.status === 403) {
                    hasActiveUploads.current = false;
                    syncNativeTransferState(false);
                    if (!cancelled) setUploadJobs([]);
                    return;
                }
                if (!response.ok) {
                    deferFailedPoll(`HTTP ${response.status}`);
                    return;
                }
                const payload = await response.json();
                if (!Array.isArray(payload.batches)) {
                    deferFailedPoll("Invalid upload status response");
                    return;
                }
                pollFailures = 0;
                setConnectionUnavailable(false);

                // One authenticated request returns the entire queue. Publish the same
                // snapshot to the browser upload worker so it never polls each child job.
                window.__storeLimitlessUploadBatchesSnapshot = payload.batches;
                window.__storeLimitlessUploadSnapshotAt = Date.now();
                window.dispatchEvent(new CustomEvent("storelimitless:upload-batches-snapshot", {
                    detail: payload.batches,
                }));

                const batches = payload.batches.map((batch) => {
                    const status = ["queued", "uploading", "paused", "completed", "error", "cancelled"].includes(batch.status) ? batch.status : "queued";
                    const totalItems = Math.max(0, Number(batch.total_items) || 0);
                    const normalized = {
                        jobId: String(batch.batch_id),
                        queuePosition: batch.queue_position == null ? null : Number(batch.queue_position),
                        awaitingSelection: batch.awaiting_selection === true,
                        transferStage: String(batch.transfer_stage || ""),
                        paused: Boolean(batch.paused) || status === "paused",
                        name: String(batch.name || "Upload task"),
                        kind: String(batch.kind || "file"),
                        directory: String(batch.directory || "/home"),
                        directories: Array.isArray(batch.directories) && batch.directories.length
                            ? [...new Set(batch.directories.map((value) => String(value || "").trim()).filter(Boolean))]
                            : [String(batch.directory || "/home")],
                        items: Array.isArray(batch.items) ? batch.items : [],
                        torrentFiles: Array.isArray(batch.torrent_files) ? batch.torrent_files : [],
                        totalItems,
                        completedItems: Math.max(0, Number(batch.completed_items) || 0),
                        currentIndex: Math.max(0, Number(batch.current_index) || 0),
                        currentName: String(batch.current_name || ""),
                        currentJobId: String(batch.current_job_id || ""),
                        status,
                        progress: status === "completed" ? 100 : Math.max(0, Math.min(99, Number(batch.progress) || 0)),
                        transfer: Math.max(0, Number(batch.transfer) || 0),
                        total: Math.max(0, Number(batch.total) || 0),
                        uploadTransfer: Math.max(0, Number(batch.upload_transfer ?? batch.transfer) || 0),
                        uploadTotal: Math.max(0, Number(batch.upload_total ?? batch.total) || 0),
                        downloadTransfer: Math.max(0, Number(batch.download_transfer) || 0),
                        downloadTotal: Math.max(0, Number(batch.download_total) || 0),
                        downloadActive: Boolean(batch.download_active),
                        downloadSpeed: Math.max(0, Number(batch.download_speed) || 0),
                        uploadSpeed: Math.max(0, Number(batch.upload_speed) || 0),
                        downloadEta: batch.download_eta == null ? null : Math.max(0, Number(batch.download_eta) || 0),
                        uploadEta: batch.upload_eta == null ? null : Math.max(0, Number(batch.upload_eta) || 0),
                        ingestionType: String(batch.ingestion_type || ""),
                        fileCounts: batch.file_counts && typeof batch.file_counts === "object" ? batch.file_counts : {},
                        lastUpdatedAt: Math.max(0, Number(batch.last_updated_at) || 0),
                        metricReceivedAt: Date.now(),
                        message: String(batch.message || status),
                        createdAt: Number(batch.created_at) || 0,
                    };

                    // The backend list endpoint already merges Redis child progress
                    // and torrent item state into this batch. No per-child HTTP reads.
                    return normalized;
                });
                // Keep terminal tasks visible until the user explicitly removes
                // one with its row action or clears terminal history from the tray.
                const visibleBatches = batches;

                // Active batches stay near-real-time; while idle, the longer interval
                // still discovers work started by another device without constant empty polls.
                const activeBatches = visibleBatches.filter((batch) => ["queued", "uploading"].includes(batch.status));
                hasActiveUploads.current = activeBatches.length > 0;
                const bridge = window.AndroidTransfers;
                if (bridge && hasActiveUploads.current) {
                    const activeBatch = activeBatches[0];
                    const overallProgress = Math.round(activeBatches.reduce((sum, batch) => sum + (batch.progress || 0), 0) / activeBatches.length);
                    const phase = activeBatch.downloadActive ? "Downloading" : activeBatch.kind === "link" ? "Importing" : "Uploading";
                    const taskName = activeBatch.currentName || activeBatch.name || "Your files";
                    const queueText = activeBatches.length > 1 ? `${activeBatches.length} transfers active` : `${activeBatch.completedItems || 0}/${activeBatch.totalItems || 1} files`;
                    try {
                        bridge.updateTransferProgress(`${phase}: ${taskName}`, `${queueText} • ${overallProgress}% complete`, overallProgress, activeBatches.every((batch) => !batch.total));
                    } catch (error) {
                        console.warn("Could not update Android transfer notification:", error);
                    }
                } else if (bridge && nativeTransferActive && !batches.some((batch) => batch.status === "paused")) {
                    const completed = batches.filter((batch) => batch.status === "completed").length;
                    const failed = batches.filter((batch) => batch.status === "error").length;
                    const cancelledCount = batches.filter((batch) => batch.status === "cancelled").length;
                    try {
                        bridge.notifyTransferFinished(completed, failed, cancelledCount);
                    } catch (error) {
                        console.warn("Could not show Android transfer result notification:", error);
                    }
                }
                syncNativeTransferState(hasActiveUploads.current);

                // Mirror pause/resume/cancel requests made from another signed-in device.
                const batchById = new Map(batches.map((batch) => [batch.jobId, batch]));
                for (const [batchId, transfer] of window.__storeLimitlessUploadTransfers?.entries?.() || []) {
                    const serverBatch = batchById.get(batchId);
                    if (serverBatch === undefined) {
                        // A poll issued before registration can return an older
                        // snapshot. Never cancel a newly accepted local job.
                        continue;
                    }
                    if (serverBatch.status === "cancelled" || serverBatch.status === "error") {
                        transfer.cancelToken.cancelled = true;
                        transfer.cancelToken.paused = false;
                        const waiters = transfer.cancelToken.pauseWaiters?.splice?.(0) || [];
                        waiters.forEach((resolve) => resolve());
                        for (const xhr of transfer.xhrs || []) xhr.abort();
                    } else if (serverBatch.status === "paused" && !transfer.cancelToken.paused) {
                        transfer.cancelToken.paused = true;
                        // Abort only in-flight chunks. Their offsets are retried after resume;
                        // completed chunks stay committed on the server.
                        for (const xhr of transfer.xhrs || []) xhr.abort();
                    } else if (serverBatch.status !== "paused" && transfer.cancelToken.paused) {
                        transfer.cancelToken.paused = false;
                        const waiters = transfer.cancelToken.pauseWaiters?.splice?.(0) || [];
                        waiters.forEach((resolve) => resolve());
                    }
                }

                if (!cancelled) setUploadJobs((previous) => [...previous.filter((job) => job.localFailure), ...visibleBatches]);

                // Refresh destination directories after terminal states. Successful browser-file
                // batches were auto-dismissed above; failed/cancelled tasks and link-import
                // history remain visible until the user dismisses them.
                for (const batch of batches) {
                    if (!["completed", "error", "cancelled"].includes(batch.status) || refreshedTerminalIds.current.has(batch.jobId)) continue;
                    refreshedTerminalIds.current.add(batch.jobId);
                    for (const directory of (batch.directories?.length ? batch.directories : [batch.directory || "/home"])) {
                        try {
                            await refreshDirectoryRef.current(directory);
                        } catch (error) {
                            console.error(`Failed to refresh ${directory} after an upload task finished:`, error);
                        }
                    }
                }
            } catch (error) {
                if (!cancelled) deferFailedPoll(error);
            } finally {
                polling = false;
                if (pollAgain) {
                    pollAgain = false;
                    scheduleNextPoll(true);
                } else {
                    scheduleNextPoll();
                }
            }
        };

        const handleUploadFileCompleted = (event) => {
            const directory = String(event.detail?.directory || "").trim();
            if (!directory) return;
            void Promise.resolve(refreshDirectoryRef.current(directory)).catch((error) => {
                console.error(`Could not refresh ${directory} after an uploaded file completed:`, error);
            });
        };

        const warnBeforeUnload = (event) => {
            const activeTransfers = window.__storeLimitlessUploadTransfers;
            const hasRunningBrowserQueue = activeTransfers instanceof Map
                && Array.from(activeTransfers.values()).some((transfer) =>
                    transfer?.cancelToken && !transfer.cancelToken.cancelled
                );
            if (!hasRunningBrowserQueue) return;
            // The selected File objects are owned by this browser tab. Reloading
            // destroys them, so warn before the user accidentally strands queued files.
            event.preventDefault();
            event.returnValue = "";
        };

        const handleNetworkState = () => refreshNetworkState((revision) => revision + 1);
        const handleOffline = () => setConnectionUnavailable(true);
        window.addEventListener("offline", handleOffline);
        window.addEventListener("storelimitless:upload-network-state", handleNetworkState);
        window.addEventListener("storelimitless:upload-batch-created", handleOptimisticBatch);
        window.addEventListener("storelimitless:upload-file-completed", handleUploadFileCompleted);
        window.addEventListener("focus", requestImmediateRefresh);
        window.addEventListener("online", requestImmediateRefresh);
        window.addEventListener("beforeunload", warnBeforeUnload);
        document.addEventListener("visibilitychange", handleVisibilityChange);

        void refreshUploadBatches();
        return () => {
            cancelled = true;
            if (pollTimer !== null) window.clearTimeout(pollTimer);
            window.removeEventListener("offline", handleOffline);
            window.removeEventListener("storelimitless:upload-network-state", handleNetworkState);
            window.removeEventListener("storelimitless:upload-batch-created", handleOptimisticBatch);
            window.removeEventListener("storelimitless:upload-file-completed", handleUploadFileCompleted);
            window.removeEventListener("focus", requestImmediateRefresh);
            window.removeEventListener("online", requestImmediateRefresh);
            window.removeEventListener("beforeunload", warnBeforeUnload);
            document.removeEventListener("visibilitychange", handleVisibilityChange);
        };
    }, [enabled]);

    /** Remove one terminal task from the shared tray. */
    const dismissUploadJob = (jobId) => {
        if (String(jobId).startsWith("local-failure:")) {
            setUploadJobs((previous) => previous.filter((job) => job.jobId !== jobId));
            return;
        }
        const token = getToken();
        if (!token) return;
        void fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(jobId)}`, {
            method: "DELETE", headers: {Authorization: `Bearer ${token}`}, cache: "no-store",
        }).then(async (response) => {
            if (!response.ok) {
                const data = await response.json().catch(() => ({}));
                throw new Error(data.detail || `Could not remove task (${response.status})`);
            }
            setUploadJobs((current) => current.filter((job) => job.jobId !== jobId));
        }).catch((error) => console.error("Could not remove upload task:", error));
    };

    /** Pause or resume a browser-driven upload without discarding completed chunks. */
    const setUploadPaused = (jobId, paused) => {
        const token = getToken();
        if (!token) return;
        const currentJob = uploadJobs.find((job) => job.jobId === jobId);
        if (currentJob?.kind !== "file") {
            console.warn("Pause/resume is currently available for file uploads only.");
            return;
        }
        if (paused && currentJob.status === "queued") {
            console.warn("Wait until the file begins uploading before pausing.");
            return;
        }
        const transfer = window.__storeLimitlessUploadTransfers?.get(jobId);
        const localTransfer = Boolean(transfer);
        const previousPaused = Boolean(transfer?.cancelToken?.paused);
        if (!localTransfer && paused) {
            console.warn("This upload was started in another tab/device. Pause it from the tab running the upload.");
        }
        if (transfer?.cancelToken) {
            transfer.cancelToken.paused = paused;
            const waiters = transfer.cancelToken.pauseWaiters?.splice?.(0) || [];
            waiters.forEach((resolve) => resolve());
            if (paused) {
                // Aborted in-flight chunks are retried by their worker after resume.
                for (const xhr of transfer.xhrs || []) xhr.abort();
            }
        }
        setUploadJobs((current) => current.map((job) => job.jobId === jobId ? {
            ...job,
            status: paused ? "paused" : "uploading",
            message: paused ? "Paused by you" : "Resuming upload",
            uploadSpeed: paused ? 0 : job.uploadSpeed,
            downloadSpeed: paused ? 0 : job.downloadSpeed,
        } : job));
        void fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(jobId)}/pause`, {
            method: "POST",
            headers: {Authorization: `Bearer ${token}`, "Content-Type": "application/json"},
            body: JSON.stringify({paused}),
            cache: "no-store",
        }).then(async (response) => {
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(data.detail || `Could not ${paused ? "pause" : "resume"} upload (${response.status})`);
            return data;
        }).catch((error) => {
            console.error("Could not change upload pause state:", error);
            if (transfer?.cancelToken) {
                // Roll back the optimistic local flag when the API rejects the
                // pause/resume request, and wake any chunk lanes that need to recover.
                transfer.cancelToken.paused = previousPaused;
                if (!previousPaused) {
                    const waiters = transfer.cancelToken.pauseWaiters?.splice?.(0) || [];
                    waiters.forEach((resolve) => resolve());
                }
            }
            setUploadJobs((current) => current.map((job) => job.jobId === jobId ? {
                ...job,
                status: previousPaused ? "paused" : "uploading",
                message: error.message || "Could not change pause state",
            } : job));
        });
    };

    /**
     * Cancel one expanded browser-file row, or the entire batch when no item index is supplied.
     * @param {string} jobId
     * @param {number | null} itemIndex
     */
    const cancelUploadJob = (jobId, itemIndex = null) => {
        const transfer = window.__storeLimitlessUploadTransfers?.get(jobId);
        const token = getToken();
        if (!token) return;

        if (Number.isInteger(itemIndex)) {
            const batch = uploadJobs.find((job) => job.jobId === jobId);
            const batchItem = batch?.items?.[itemIndex];
            const itemStatus = String(batchItem?.status || "queued");
            const terminal = ["completed", "error", "failed", "cancelled", "skipped"].includes(itemStatus);

            if (!terminal && batch && batch.kind !== "file") {
                // Torrent and remote-import rows are managed by backend workers, not browser XHRs.
                setUploadJobs((current) => current.map((job) => job.jobId !== jobId ? job : ({
                    ...job,
                    items: (job.items || []).map((item, index) => index === itemIndex
                        ? {...item, status: "cancelled", message: "Cancelling this item"}
                        : item),
                })));
                void fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(jobId)}/items/${itemIndex}/cancel`, {
                    method: "POST",
                    headers: {Authorization: `Bearer ${token}`},
                    cache: "no-store",
                }).then(async (response) => {
                    const data = await response.json().catch(() => ({}));
                    if (!response.ok) throw new Error(data.detail || `Could not cancel item (${response.status})`);
                    const finalStatus = String(data.item_status || "cancelled");
                    setUploadJobs((current) => current.map((job) => job.jobId !== jobId ? job : ({
                        ...job,
                        items: (job.items || []).map((item, index) => index === itemIndex
                            ? {...item, status: finalStatus, message: finalStatus === "completed" ? "Completed" : "Cancelled by you"}
                            : item),
                    })));
                }).catch((error) => console.error("Could not cancel queued import item:", error));
                return;
            }

            // Browser file-row cancellation aborts only this child's chunk requests.
            if (transfer) {
                if (!(transfer.cancelledItemIndexes instanceof Set)) transfer.cancelledItemIndexes = new Set();
                transfer.cancelledItemIndexes.add(itemIndex);
                const currentBatch = uploadJobs.find((job) => job.jobId === jobId);
                const isCurrentItem = Number(currentBatch?.currentIndex || 0) === itemIndex;
                if (isCurrentItem) {
                    for (const xhr of transfer.xhrs || []) xhr.abort();
                }
            }

            setUploadJobs((current) => current.map((job) => {
                if (job.jobId !== jobId || !Array.isArray(job.items) || !job.items[itemIndex]) return job;
                const items = job.items.map((item, index) => index === itemIndex
                    ? {...item, status: "cancelled", message: "Cancelling this file"}
                    : item);
                return {...job, items};
            }));

            void fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(jobId)}/items/${itemIndex}/cancel`, {
                method: "POST",
                headers: {Authorization: `Bearer ${token}`},
                cache: "no-store",
            }).then(async (response) => {
                const data = await response.json().catch(() => ({}));
                if (!response.ok) {
                    throw new Error(data.detail || `Could not cancel file (${response.status})`);
                }
                const finalStatus = String(data.item_status || "cancelled");
                if (finalStatus === "completed") transfer?.cancelledItemIndexes?.delete?.(itemIndex);
                setUploadJobs((current) => current.map((job) => {
                    if (job.jobId !== jobId || !Array.isArray(job.items) || !job.items[itemIndex]) return job;
                    const items = job.items.map((item, index) => index === itemIndex
                        ? {
                            ...item,
                            status: finalStatus,
                            message: finalStatus === "completed" ? "Uploaded successfully" : "Cancelled by you",
                            ...(finalStatus === "completed" && {
                                progress: 100,
                                transfer: Number(item.size || item.total) || 0,
                                total: Number(item.size || item.total) || 0,
                            }),
                        }
                        : item);
                    return {...job, items};
                }));
            }).catch(async (error) => {
                console.error("Could not cancel individual upload file:", error);
                // If the batch-item route lost a race, fall back to cancelling the
                // active child directly. File-child terminal reconciliation keeps the
                // parent browser queue alive and advances it after this child stops.
                const currentBatch = uploadJobs.find((job) => job.jobId === jobId);
                const childId = Number(currentBatch?.currentIndex || 0) === itemIndex
                    ? String(transfer?.activeJobId || "")
                    : "";
                if (childId) {
                    try {
                        const fallback = await fetch(`${API_URL}/auth/upload-jobs/${encodeURIComponent(childId)}/cancel`, {
                            method: "POST",
                            headers: {Authorization: `Bearer ${token}`},
                            cache: "no-store",
                        });
                        if (!fallback.ok) {
                            const data = await fallback.json().catch(() => ({}));
                            throw new Error(data.detail || `Could not cancel active file (${fallback.status})`);
                        }
                    } catch (fallbackError) {
                        console.error("Could not cancel active child upload:", fallbackError);
                    }
                }
            });
            return;
        }

        // Batch-level cancel retains the original behaviour: stop the current file
        // and prevent all remaining queued items from starting.
        if (transfer) {
            transfer.cancelToken.cancelled = true;
            transfer.cancelToken.paused = false;
            const waiters = transfer.cancelToken.pauseWaiters?.splice?.(0) || [];
            waiters.forEach((resolve) => resolve());
            for (const xhr of transfer.xhrs || []) xhr.abort();
        }
        setUploadJobs((current) => current.map((job) => job.jobId === jobId ? {
            ...job, status: "cancelled", message: "Cancelling upload task",
        } : job));
        void fetch(`${API_URL}/auth/upload-batches/${encodeURIComponent(jobId)}/cancel`, {
            method: "POST", headers: {Authorization: `Bearer ${token}`}, cache: "no-store",
        }).then(async (response) => {
            if (!response.ok) {
                const data = await response.json().catch(() => ({}));
                throw new Error(data.detail || `Could not cancel task (${response.status})`);
            }
        }).catch((error) => console.error("Could not cancel upload task:", error));
    };

    /** Remove terminal upload history without cancelling or mutating active transfers. */
    const clearAllUploadJobs = () => {
        const token = getToken();
        if (!token) return;

        void fetch(`${API_URL}/auth/upload-batches`, {
            method: "DELETE", headers: {Authorization: `Bearer ${token}`}, cache: "no-store",
        }).then(async (response) => {
            const data = await response.json().catch(() => ({}));
            if (!response.ok) {
                throw new Error(data.detail || `Could not clear upload tray (${response.status})`);
            }

            // Entire terminal batches are removed. Within an active multi-file batch,
            // the server marks terminal rows dismissed without removing or reindexing
            // the underlying items, so queued and uploading siblings remain untouched.
            const removedIds = new Set(
                Array.isArray(data.removed_batch_ids)
                    ? data.removed_batch_ids.map((id) => String(id))
                    : uploadJobs
                        .filter((job) => ["completed", "error", "failed", "cancelled"].includes(String(job.status)))
                        .map((job) => String(job.jobId))
            );
            const dismissedItems = data.dismissed_items && typeof data.dismissed_items === "object"
                ? data.dismissed_items
                : {};

            setUploadJobs((current) => current
                .filter((job) => !job.localFailure && !removedIds.has(String(job.jobId)))
                .map((job) => {
                    const indexes = new Set(
                        Array.isArray(dismissedItems[String(job.jobId)])
                            ? dismissedItems[String(job.jobId)].map(Number)
                            : []
                    );
                    if (!indexes.size || !Array.isArray(job.items)) return job;
                    return {
                        ...job,
                        items: job.items.map((item, index) => indexes.has(index)
                            ? {...item, dismissed: true}
                            : item),
                    };
                }));

            const transfers = window.__storeLimitlessUploadTransfers;
            for (const jobId of removedIds) transfers?.delete?.(jobId);
        }).catch((error) => console.error("Could not clear upload history:", error));
    };

    const displayedJobs = uploadJobs.map((job) => {
        const control = window.__storeLimitlessUploadTransfers?.get?.(job.jobId)?.cancelToken;
        if (!control || control.cancelled || control.paused || job.kind !== "file"
            || !["queued", "uploading"].includes(job.status)
            || !(control.networkWaiting || connectionUnavailable || navigator.onLine === false)) return job;
        // No fresh server snapshot: retain the last measured ingress rate and
        // lower it as the disconnected interval grows. Storage can still be
        // uploading already-received chunks, so retain its last server estimate.
        const now = Math.max(metricClock, Date.now());
        const elapsed = Math.max(0, now - (job.metricReceivedAt || now)) / 1000;
        const downloadSpeed = job.downloadSpeed * 8 / (8 + elapsed);
        const remaining = Math.max(0, job.downloadTotal - job.downloadTransfer);
        return {...job, networkWaiting: true, message: "Waiting for internet connection",
            downloadSpeed, downloadEta: remaining && downloadSpeed > 0 ? remaining / downloadSpeed : job.downloadEta};
    });
    return {uploadJobs: displayedJobs, dismissUploadJob, cancelUploadJob, pauseUploadJob: (jobId) => setUploadPaused(jobId, true), resumeUploadJob: (jobId) => setUploadPaused(jobId, false), clearAllUploadJobs};
}
