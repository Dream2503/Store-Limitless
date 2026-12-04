import {useModalBack} from "../../../useModalBack.js";
import {useEffect, useRef, useState} from "react";
import {createPortal} from "react-dom";
import {useLocation, useNavigate} from "react-router-dom";
import {API_URL, iconBtn, iconBtnDanger} from "../constants.js";
import {formatFileSize, getToken} from "../utils.js";
import {uploadPercent as confirmedUploadPercent, displayPercent} from "../uploadProgress.js";

import {getTorrentKey, TRAY_DOCK_STORAGE_KEY, TRAY_EDGE_GAP_PX, TRAY_DRAG_THRESHOLD_PX, TRAY_DOCK_ANIMATION_MS, clampTrayCoordinate, readSavedTrayDock} from "./uploadTrayHelpers.js";
import {Icon, patchBatch, runTorrentImport, TorrentSelectionDialog, expandBrowserFileQueue, UploadJobCard} from "./UploadJobCards.jsx";

export default function UploadJobsTray({
    uploadJobs = [],
    cancelUploadJob,
    pauseUploadJob,
    resumeUploadJob,
    dismissUploadJob,
    clearAllUploadJobs,
    fullscreen = false,
    hidden = false,
    onMinimize,
}) {
    const navigate = useNavigate();
    const location = useLocation();
    const [maximized, setMaximized] = useState(false);
    const [minimized, setMinimized] = useState(false);
    const trayMaximized = fullscreen || maximized;
    const trayRef = useRef(null);
    const trayDragRef = useRef(null);
    const suppressMinimizedClickRef = useRef(false);
    const [dockPosition, setDockPosition] = useState(readSavedTrayDock);
    const dockPositionRef = useRef(dockPosition);
    dockPositionRef.current = dockPosition;
    const [floatingPosition, setFloatingPosition] = useState(null);
    const [trayDragging, setTrayDragging] = useState(false);
    const returnTo = typeof location.state?.returnTo === "string" && /^\/home(?:\/|$)/.test(location.state.returnTo)
        ? location.state.returnTo
        : "/home";
    const [selectionJob, setSelectionJob] = useState(null); // non-null means the picker is open
    const [selection, setSelection] = useState({});         // torrentKey -> selected file indexes
    const [selectionIndex, setSelectionIndex] = useState(0);
    const [starting, setStarting] = useState(false);
    const [error, setError] = useState("");
    const [cancelingItems, setCancelingItems] = useState(() => new Map());
    const cancelQueuedUploadItem = async (jobId, itemIndex) => {
        const index = Number(itemIndex);
        if (!Number.isInteger(index)) return;
        setCancelingItems((current) => {
            const next = new Map(current);
            const pending = new Set(next.get(jobId) || []);
            pending.add(index);
            next.set(jobId, pending);
            return next;
        });
        try {
            await cancelUploadJob?.(jobId, index);
        } finally {
            setCancelingItems((current) => {
                const next = new Map(current);
                const pending = new Set(next.get(jobId) || []);
                pending.delete(index);
                if (pending.size) next.set(jobId, pending);
                else next.delete(jobId);
                return next;
            });
        }
    };
    const clearTasks = clearAllUploadJobs;
    // Batches that have already prompted automatically, so the frequent polling refresh
    // can't reopen a picker the user deliberately closed.
    const promptedRef = useRef(new Set());

    function handleTrayPointerDown(event) {
        if (fullscreen || trayMaximized || trayDragRef.current) return;
        if (event.pointerType === "mouse" && event.button !== 0) return;
        const interactiveTarget = event.target instanceof Element
            ? event.target.closest("button, a, input, select, textarea, [role='button']")
            : null;
        if (interactiveTarget && interactiveTarget !== event.currentTarget) return;

        const tray = trayRef.current;
        if (!tray) return;

        const rect = tray.getBoundingClientRect();
        trayDragRef.current = {
            pointerId: event.pointerId,
            startX: event.clientX,
            startY: event.clientY,
            grabX: event.clientX - rect.left,
            grabY: event.clientY - rect.top,
            left: rect.left,
            top: rect.top,
            active: false,
        };

        try {
            event.currentTarget.setPointerCapture(event.pointerId);
        } catch {
            // Pointer capture is unavailable in a few embedded WebView versions.
        }
    }

    function handleTrayPointerMove(event) {
        const drag = trayDragRef.current;
        const tray = trayRef.current;
        if (!drag || drag.pointerId !== event.pointerId || !tray || fullscreen || trayMaximized) return;

        if (!drag.active) {
            const deltaX = event.clientX - drag.startX;
            const deltaY = event.clientY - drag.startY;
            if (Math.hypot(deltaX, deltaY) < TRAY_DRAG_THRESHOLD_PX) return;

            drag.active = true;
            // Detach from its dock exactly where it was grabbed. The tray then
            // follows the pointer freely; docking is deliberately deferred to release.
            setFloatingPosition({left: drag.left, top: drag.top});
            setTrayDragging(true);
        }

        const rect = tray.getBoundingClientRect();
        const maxLeft = Math.max(TRAY_EDGE_GAP_PX, window.innerWidth - rect.width - TRAY_EDGE_GAP_PX);
        const maxTop = Math.max(TRAY_EDGE_GAP_PX, window.innerHeight - rect.height - TRAY_EDGE_GAP_PX);
        const left = clampTrayCoordinate(event.clientX - drag.grabX, TRAY_EDGE_GAP_PX, maxLeft);
        const top = clampTrayCoordinate(event.clientY - drag.grabY, TRAY_EDGE_GAP_PX, maxTop);

        drag.left = left;
        drag.top = top;
        setFloatingPosition({left, top});
        event.preventDefault();
    }

    function finishTrayDrag(event) {
        const drag = trayDragRef.current;
        if (!drag || event && drag.pointerId !== event.pointerId) return;

        trayDragRef.current = null;
        if (drag.active) {
            const tray = trayRef.current;
            const rect = tray?.getBoundingClientRect();
            if (rect) {
                const viewportWidth = window.innerWidth;
                const viewportHeight = window.innerHeight;
                const gaps = {
                    top: rect.top,
                    right: viewportWidth - rect.right,
                    bottom: viewportHeight - rect.bottom,
                    left: rect.left,
                };
                const edge = Object.keys(gaps).reduce((nearest, candidate) => (
                    gaps[candidate] < gaps[nearest] ? candidate : nearest
                ), "top");
                const maxLeft = Math.max(TRAY_EDGE_GAP_PX, viewportWidth - rect.width - TRAY_EDGE_GAP_PX);
                const maxTop = Math.max(TRAY_EDGE_GAP_PX, viewportHeight - rect.height - TRAY_EDGE_GAP_PX);
                const horizontalEdge = edge === "top" || edge === "bottom";
                const offset = horizontalEdge
                    ? clampTrayCoordinate(rect.left, TRAY_EDGE_GAP_PX, maxLeft)
                    : clampTrayCoordinate(rect.top, TRAY_EDGE_GAP_PX, maxTop);
                const target = {
                    left: edge === "left" ? TRAY_EDGE_GAP_PX
                        : edge === "right" ? maxLeft : offset,
                    top: edge === "top" ? TRAY_EDGE_GAP_PX
                        : edge === "bottom" ? maxTop : offset,
                };
                const nextDock = {edge, offset};

                dockPositionRef.current = nextDock;
                setDockPosition(nextDock);
                // Keep the tray in pixel coordinates for the settling animation.
                // Once the transition finishes, dock-derived coordinates match,
                // so switching back cannot cause a visual jump.
                setFloatingPosition(target);
                setTrayDragging(false);
                try {
                    window.localStorage.setItem(TRAY_DOCK_STORAGE_KEY, JSON.stringify(nextDock));
                } catch {
                    // The tray remains movable for this session when storage is unavailable.
                }

                if (minimized) {
                    suppressMinimizedClickRef.current = true;
                    window.setTimeout(() => {
                        suppressMinimizedClickRef.current = false;
                    }, 0);
                }
            }
        } else {
            setTrayDragging(false);
        }

        if (event) {
            try {
                if (event.currentTarget.hasPointerCapture(event.pointerId)) {
                    event.currentTarget.releasePointerCapture(event.pointerId);
                }
            } catch {
                // Pointer capture may already have been released by the browser.
            }
        }
    }

    useEffect(() => {
        if (trayDragging || !floatingPosition) return undefined;
        const timeoutId = window.setTimeout(() => {
            setFloatingPosition(null);
        }, TRAY_DOCK_ANIMATION_MS + 40);
        return () => window.clearTimeout(timeoutId);
    }, [floatingPosition, trayDragging]);

    useEffect(() => {
        if (hidden || fullscreen || maximized) return;

        const clampSavedPosition = () => {
            if (trayDragRef.current?.active) return;
            const tray = trayRef.current;
            const current = dockPositionRef.current;
            if (!tray || !current) return;

            const rect = tray.getBoundingClientRect();
            const horizontal = current.edge === "top" || current.edge === "bottom";
            const maximum = horizontal
                ? Math.max(TRAY_EDGE_GAP_PX, window.innerWidth - rect.width - TRAY_EDGE_GAP_PX)
                : Math.max(TRAY_EDGE_GAP_PX, window.innerHeight - rect.height - TRAY_EDGE_GAP_PX);
            const next = {
                ...current,
                offset: clampTrayCoordinate(current.offset, TRAY_EDGE_GAP_PX, maximum),
            };
            dockPositionRef.current = next;
            setDockPosition(next);
        };

        window.addEventListener("resize", clampSavedPosition);
        clampSavedPosition();
        return () => window.removeEventListener("resize", clampSavedPosition);
    }, [hidden, fullscreen, maximized, uploadJobs.length, selectionJob]);

    function openSelection(job) {
        if (!job || !job.awaitingSelection || !Array.isArray(job.torrentFiles) || job.torrentFiles.length !== 1) return;
        promptedRef.current.add(job.jobId);
        setSelectionJob(job);
        setSelectionIndex(0);
        setError("");
        setSelection(Object.fromEntries(job.torrentFiles.map((torrent, i) => [getTorrentKey(torrent, i), (Array.isArray(torrent.files) ? torrent.files : []).map((file) => Number(file.index)),])));
    }

    function closeSelection() {
        setSelectionJob(null);
        setError("");
    }

    // Once torrent metadata has resolved, prompt for file selection automatically.
    useEffect(() => {
        if (selectionJob) return;
        const queued = uploadJobs.find((job) => job.awaitingSelection === true && job.status === "queued" && job.torrentFiles?.length === 1 && ["torrent", "http-directory", "youtube-playlist"].includes(String(job.torrentFiles[0]?.sourceType || "torrent")) && !promptedRef.current.has(job.jobId));
        if (queued) openSelection(queued);
    }, [uploadJobs, selectionJob]);

    function toggleFile(torrentKey, fileIndex) {
        setSelection((current) => {
            const next = new Set(current[torrentKey] || []);
            const index = Number(fileIndex);
            if (next.has(index)) next.delete(index); else next.add(index);
            return {...current, [torrentKey]: [...next]};
        });
    }

    async function startImport() {
        if (!selectionJob || starting) return;
        const job = selectionJob;
        let pickerClosed = false;
        setStarting(true);
        setError("");
        try {
            await runTorrentImport(job, selection, () => {
                pickerClosed = true;
                setSelectionJob(null);
                setStarting(false);
            });
        } catch (err) {
            const sourceLabel = job?.torrentFiles?.[0]?.sourceType === "http-directory" ? "directory import" : job?.torrentFiles?.[0]?.sourceType === "youtube-playlist" ? "playlist import" : "torrent download";
            const message = err instanceof Error ? err.message : `Could not start ${sourceLabel}.`;
            const token = getToken();

            if (!pickerClosed) {
                setError(message);
                // A start failure must remain retryable. Restore the queued state instead
                // of making this task terminal before the torrent child was accepted.
                if (token) {
                    void patchBatch(token, job.jobId, {
                        status: "queued",
                        message: `Could not start ${sourceLabel}: ${message}`,
                    }).catch((patchError) => console.error("Could not restore torrent task after start failure:", patchError));
                }
            } else if (err?.terminalStatus) {
                if (token) {
                    void patchBatch(token, job.jobId, {
                        status: err.terminalStatus,
                        message,
                    }).catch((patchError) => console.error("Could not save torrent task failure:", patchError));
                }
            } else {
                // A temporary progress/API failure after the child started must not mark
                // the parent terminal; the backend reconciles the batch from child state.
                if (token) {
                    void patchBatch(token, job.jobId, {
                        status: "uploading",
                        message: `Import started; waiting for server progress: ${message}`,
                    }).catch((patchError) => console.error("Could not save torrent recovery state:", patchError));
                }
            }
        } finally {
            if (!pickerClosed) setStarting(false);
        }
    }

    const trayVisible = !hidden && (fullscreen || location.pathname !== "/upload-tray") &&
        Boolean(uploadJobs.length || selectionJob || fullscreen);
    useModalBack(trayVisible && Boolean(selectionJob && selectionJob.torrentFiles?.[selectionIndex]),
        () => { if (!starting) closeSelection(); }, 1000);
    useModalBack(trayVisible && !fullscreen && !minimized, () => {
        if (maximized) setMaximized(false);
        else setMinimized(true);
    }, maximized ? 500 : 10);

    // Hide the portal, backdrop and picker without resetting tray or upload state.
    if (hidden || (!uploadJobs.length && !selectionJob && !fullscreen)) return null;

    const displayJobs = uploadJobs.slice().reverse().flatMap((job) => expandBrowserFileQueue(job));
    const activeCount = displayJobs.filter((job) => ["queued", "uploading", "paused"].includes(job.status)).length;
    const totalCount = displayJobs.length;
    const trayPositionStyle = !fullscreen && !trayMaximized
        ? (() => {
            const rect = trayRef.current?.getBoundingClientRect();
            const width = rect?.width || Math.min(512, Math.max(0, window.innerWidth - 32));
            const height = rect?.height || 0;
            const maxLeft = Math.max(TRAY_EDGE_GAP_PX, window.innerWidth - width - TRAY_EDGE_GAP_PX);
            const maxTop = Math.max(TRAY_EDGE_GAP_PX, window.innerHeight - height - TRAY_EDGE_GAP_PX);
            let position = floatingPosition;

            if (!position && dockPosition) {
                const horizontalEdge = dockPosition.edge === "top" || dockPosition.edge === "bottom";
                const offset = horizontalEdge
                    ? clampTrayCoordinate(dockPosition.offset, TRAY_EDGE_GAP_PX, maxLeft)
                    : clampTrayCoordinate(dockPosition.offset, TRAY_EDGE_GAP_PX, maxTop);
                position = {
                    left: dockPosition.edge === "left" ? TRAY_EDGE_GAP_PX
                        : dockPosition.edge === "right" ? maxLeft : offset,
                    top: dockPosition.edge === "top" ? TRAY_EDGE_GAP_PX
                        : dockPosition.edge === "bottom" ? maxTop : offset,
                };
            }

            if (!position) return undefined;
            return {
                position: "fixed",
                left: `${clampTrayCoordinate(position.left, TRAY_EDGE_GAP_PX, maxLeft)}px`,
                top: `${clampTrayCoordinate(position.top, TRAY_EDGE_GAP_PX, maxTop)}px`,
                right: "auto",
                bottom: "auto",
                transition: trayDragging
                    ? "none"
                    : "left 240ms cubic-bezier(0.2, 0.8, 0.2, 1), top 240ms cubic-bezier(0.2, 0.8, 0.2, 1)",
                willChange: trayDragging ? "left, top" : "auto",
            };
        })()
        : undefined;

    const leaveFullscreen = () => {
        if (onMinimize) {
            onMinimize();
        } else {
            navigate(returnTo, {replace: true});
        }
    };

    // Render outside the cached dashboard stacking context. The dashboard remains
    // mounted behind routes such as /clipboard, and its z-index would otherwise
    // trap this tray beneath the clipboard page sticky header.
    return createPortal((<>
        <style>{`
            .upload-tray-scrollbar { scrollbar-width: thin; scrollbar-color: #3b6955 transparent; overscroll-behavior: contain; }
            .upload-tray-scrollbar::-webkit-scrollbar { width: 5px; }
            .upload-tray-scrollbar::-webkit-scrollbar-track { background: transparent; margin-block: 8px; }
            .upload-tray-scrollbar::-webkit-scrollbar-thumb { background: #355343; border: 1px solid transparent; border-radius: 999px; background-clip: padding-box; transition: background-color 180ms ease; }
            .upload-tray-scrollbar::-webkit-scrollbar-thumb:hover { background: #3ecf8e; background-clip: padding-box; }
            @media (prefers-reduced-motion: reduce) { .upload-tray-scrollbar::-webkit-scrollbar-thumb { transition: none; } }
        `}</style>

        {trayMaximized && !fullscreen && <div data-no-pull-refresh="true" className="fixed inset-0 z-[250] bg-black/60 backdrop-blur-sm" aria-hidden="true" style={{visibility: "visible", pointerEvents: "auto"}}/>}
        <aside ref={trayRef} aria-label="Upload tray" data-no-pull-refresh="true"
               style={{visibility: "visible", pointerEvents: "auto", ...trayPositionStyle}}
               className={`min-w-0 overflow-hidden bg-[#111713] ${fullscreen
                   ? "flex h-[100dvh] w-full flex-col"
                   : trayMaximized
                       ? "fixed inset-3 z-[260] flex flex-col rounded-xl border border-[#303b34] shadow-2xl shadow-black/60"
                       : "fixed bottom-4 right-4 left-auto z-[120] w-[min(32rem,calc(100vw-2rem))] rounded-xl border border-[#303b34] shadow-2xl shadow-black/40"}`}>
            {minimized && !fullscreen ? (
                <button
                        type="button"
                        onClick={() => {
                            if (suppressMinimizedClickRef.current) {
                                suppressMinimizedClickRef.current = false;
                                return;
                            }
                            setMinimized(false);
                        }}
                        onPointerDown={handleTrayPointerDown}
                        onPointerMove={handleTrayPointerMove}
                        onPointerUp={finishTrayDrag}
                        onPointerCancel={finishTrayDrag}
                        className="flex w-full touch-none cursor-grab items-center gap-3 px-4 py-3 text-left select-none transition-colors hover:bg-[#18221b] active:cursor-grabbing"
                        aria-label="Expand upload tray">
                    <Icon name="checklist" className="text-[19px] text-[#3ecf8e]"/>
                    <span className="text-sm font-medium">Upload tray</span>
                    <span className="ml-auto text-xs text-[#9bbba7]">{activeCount} active · {totalCount} total</span>
                    <Icon name="expand_less" className="text-[18px] text-[#9bbba7]"/>
                </button>
            ) : <>
                <header
                    onPointerDown={handleTrayPointerDown}
                    onPointerMove={handleTrayPointerMove}
                    onPointerUp={finishTrayDrag}
                    onPointerCancel={finishTrayDrag}
                    className={`flex items-center justify-between gap-3 border-b border-[#29362e] bg-[#151d18] px-4 py-3 ${!fullscreen && !trayMaximized ? "cursor-grab select-none touch-none active:cursor-grabbing" : ""}`}>
                    <div className="flex min-w-0 items-center gap-2.5">
                        <Icon name="checklist" className="text-[19px] text-[#3ecf8e]"/>
                        <h2 className="text-base font-medium text-[#f3f7f4]">Upload tray</h2>
                        {activeCount > 0 &&
                            <span className="rounded-full border border-[#2b4938] bg-[#1c2c22] px-2 py-0.5 text-[12px] tabular-nums text-[#b0c8b9]">
                                {activeCount} active
                            </span>}
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                        <button type="button"
                                onClick={() => {
                                    if (fullscreen) {
                                        leaveFullscreen();
                                    } else {
                                        setMaximized((current) => !current);
                                        setMinimized(false);
                                    }
                                }}
                                className="flex h-7 w-7 items-center justify-center rounded-md text-[#9bbba7] transition-colors hover:bg-white/5 hover:text-[#f3f7f4]"
                                title={trayMaximized ? "Restore upload tray" : "Maximize upload tray"}
                                aria-label={trayMaximized ? "Restore upload tray" : "Maximize upload tray"}>
                            <Icon name={trayMaximized ? "close_fullscreen" : "open_in_full"} className="text-[17px]"/>
                        </button>
                        <button type="button"
                                onClick={() => {
                                    if (fullscreen) {
                                        leaveFullscreen();
                                    } else {
                                        setMaximized(false);
                                        setMinimized(true);
                                    }
                                }}
                                className="flex h-7 w-7 items-center justify-center rounded-md text-[#9bbba7] transition-colors hover:bg-white/5 hover:text-[#f3f7f4]"
                                title="Minimize upload tray"
                                aria-label="Minimize upload tray">
                            <Icon name={minimized ? "expand_less" : "minimize"} className="text-[17px]"/>
                        </button>
                        {typeof clearTasks === "function" && <button type="button" onClick={() => clearTasks()}
                                className="rounded-md px-2 py-1 text-[12px] text-[#b0c8b9] transition-colors hover:bg-white/5 hover:text-[#f3f7f4]"
                                title="Clear completed, failed, and cancelled uploads">
                            Clear uploads
                        </button>}
                    </div>
                </header>

                <div className={`upload-tray-scrollbar min-h-0 flex-1 space-y-1.5 overflow-y-auto p-2 ${trayMaximized ? "" : "max-h-[min(62dvh,36rem)]"}`}>
                    {!displayJobs.length && <div className="flex min-h-48 flex-col items-center justify-center px-4 py-10 text-center">
                        <Icon name="checklist" className="text-3xl text-[#3b5144]"/>
                        <p className="mt-3 text-sm text-[#c6d2ca]">No uploads yet</p>
                        <p className="mt-1 text-xs text-[#718477]">Uploads and imports will appear here with live progress.</p>
                    </div>}
                    {displayJobs.map((displayJob) => (
                        <UploadJobCard key={displayJob.displayKey || displayJob.jobId} job={displayJob} onSelectFiles={openSelection}
                                       onPause={pauseUploadJob} onResume={resumeUploadJob}
                                       onCancel={cancelUploadJob} onCancelItem={cancelQueuedUploadItem}
                                       cancelingItems={cancelingItems.get(displayJob.jobId)}
                                       onDismiss={dismissUploadJob}/>
                    ))}
                </div>
            </>}

            {selectionJob && selectionJob.torrentFiles?.[selectionIndex] && <TorrentSelectionDialog
                job={selectionJob}
                torrentIndex={selectionIndex}
                selection={selection}
                starting={starting}
                error={error}
                onToggle={toggleFile}
                onSetAll={(key, indexes) => setSelection((current) => ({...current, [key]: indexes}))}
                onClose={closeSelection}
                onNext={() => {
                    setError("");
                    setSelectionIndex((i) => i + 1);
                }}
                onStart={startImport}
            />}
        </aside>
    </>), document.body);
}