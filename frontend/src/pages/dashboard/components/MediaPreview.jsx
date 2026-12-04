import {useCallback, useEffect, useLayoutEffect, useRef, useState} from "react";
import {PreviewMessage, getPreviewUrl} from "./previewShared.jsx";
import {queuePlaybackCheckpoint} from "./LibraryModal.jsx";
import {getToken} from "../utils.js";
import {PDFDocumentViewer} from "./PDFDocumentViewer.jsx";
import {storedDuration} from "./previewMetadata.js";

/**
 * Format media playback time without showing invalid or infinite duration values.
 * @param {number} seconds
 */
function formatMediaTime(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
    const minutes = Math.floor(seconds / 60);
    const remainder = Math.floor(seconds % 60).toString().padStart(2, "0");
    const hours = Math.floor(minutes / 60);
    return hours > 0
        ? `${hours}:${(minutes % 60).toString().padStart(2, "0")}:${remainder}`
        : `${minutes}:${remainder}`;
}

/**
 * Clamp image zoom to a useful range shared by all image interactions.
 * @param {number} value
 */
function clampPreviewZoom(value) {
    return Math.max(0.25, Math.min(5, value));
}

/**
 * Image preview with wheel zoom, touch pinch zoom, and a small themed zoom toolbar.
 * The image is sized in layout (rather than only transformed) so the viewer can scroll
 * to every edge after zooming in.
 */
function ImageFilePreview({src, fileName, onError, resumeState, onResumeStateChange}) {
    const viewportRef = useRef(null);
    const imageRef = useRef(null);
    const pointersRef = useRef(new Map());
    const pinchRef = useRef(null);
    const dragRef = useRef(null);
    const zoomAnchorRef = useRef(null);
    const resumeAppliedRef = useRef(false);
    const resumeRestoringRef = useRef(false);
    const [loaded, setLoaded] = useState(false);
    const [zoom, setZoom] = useState(1);
    const [isPanning, setIsPanning] = useState(false);
    const [naturalSize, setNaturalSize] = useState(null);
    const [viewportSize, setViewportSize] = useState({width: 0, height: 0});

    useEffect(() => {
        setLoaded(false);
        resumeAppliedRef.current = false;
        resumeRestoringRef.current = false;
        setZoom(1);
        setNaturalSize(null);
        pointersRef.current.clear();
        pinchRef.current = null;
        dragRef.current = null;
        zoomAnchorRef.current = null;
        setIsPanning(false);
        if (viewportRef.current) {
            viewportRef.current.scrollTo({left: 0, top: 0, behavior: "auto"});
        }
    }, [src]);

    useEffect(() => {
        const element = viewportRef.current;
        if (!element) return undefined;

        const updateSize = () => setViewportSize({
            width: element.clientWidth,
            height: element.clientHeight,
        });
        updateSize();

        if (typeof ResizeObserver !== "undefined") {
            const observer = new ResizeObserver(updateSize);
            observer.observe(element);
            return () => observer.disconnect();
        }
        window.addEventListener("resize", updateSize);
        return () => window.removeEventListener("resize", updateSize);
    }, []);

    /**
     * Save the image point under a screen coordinate before changing its size.
     * After React lays out the new dimensions, that same point is kept under the
     * cursor or pinch midpoint rather than jumping toward the image centre.
     */
    const zoomToPoint = useCallback((nextZoom, clientX, clientY) => {
        const viewport = viewportRef.current;
        const image = imageRef.current;
        if (!viewport || !image) return;

        const viewportRect = viewport.getBoundingClientRect();
        const imageRect = image.getBoundingClientRect();
        const pointX = Number.isFinite(clientX) ? clientX : viewportRect.left + viewport.clientWidth / 2;
        const pointY = Number.isFinite(clientY) ? clientY : viewportRect.top + viewport.clientHeight / 2;

        zoomAnchorRef.current = {
            ratioX: imageRect.width > 0 ? Math.max(0, Math.min(1, (pointX - imageRect.left) / imageRect.width)) : 0.5,
            ratioY: imageRect.height > 0 ? Math.max(0, Math.min(1, (pointY - imageRect.top) / imageRect.height)) : 0.5,
            localX: pointX - viewportRect.left,
            localY: pointY - viewportRect.top,
        };
        setZoom(clampPreviewZoom(nextZoom));
    }, []);

    useLayoutEffect(() => {
        const viewport = viewportRef.current;
        if (!loaded || !naturalSize || !viewport || viewportSize.width <= 0 || viewportSize.height <= 0 || resumeAppliedRef.current) return;
        const state = resumeState?.kind === "image" ? resumeState : null;
        const targetZoom = clampPreviewZoom(Number(state?.zoom) || 1);
        if (Math.abs(zoom - targetZoom) > 0.001) {
            setZoom(targetZoom);
            return;
        }
        resumeRestoringRef.current = true;
        const maxX = Math.max(0, viewport.scrollWidth - viewport.clientWidth);
        const maxY = Math.max(0, viewport.scrollHeight - viewport.clientHeight);
        viewport.scrollLeft = maxX * Math.max(0, Math.min(1, Number(state?.scroll_x) || 0));
        viewport.scrollTop = maxY * Math.max(0, Math.min(1, Number(state?.scroll_y) || 0));
        resumeAppliedRef.current = true;
        const frame = window.requestAnimationFrame(() => {
            resumeRestoringRef.current = false;
        });
        return () => window.cancelAnimationFrame(frame);
    }, [loaded, naturalSize, resumeState, viewportSize, zoom]);

    useEffect(() => {
        const viewport = viewportRef.current;
        if (!loaded || !resumeAppliedRef.current || !viewport || !onResumeStateChange) return;
        const frame = window.requestAnimationFrame(() => {
            const maxX = Math.max(0, viewport.scrollWidth - viewport.clientWidth);
            const maxY = Math.max(0, viewport.scrollHeight - viewport.clientHeight);
            onResumeStateChange({
                kind: "image",
                zoom,
                scroll_x: maxX > 0 ? Math.max(0, Math.min(1, viewport.scrollLeft / maxX)) : 0,
                scroll_y: maxY > 0 ? Math.max(0, Math.min(1, viewport.scrollTop / maxY)) : 0,
            });
        });
        return () => window.cancelAnimationFrame(frame);
    }, [loaded, naturalSize, onResumeStateChange, viewportSize, zoom]);

    useEffect(() => {
        const anchor = zoomAnchorRef.current;
        if (!anchor || !imageRef.current || !viewportRef.current) return undefined;

        const frame = window.requestAnimationFrame(() => {
            const viewport = viewportRef.current;
            const image = imageRef.current;
            if (!viewport || !image) return;

            const viewportRect = viewport.getBoundingClientRect();
            const imageRect = image.getBoundingClientRect();
            const targetX = viewportRect.left + anchor.localX;
            const targetY = viewportRect.top + anchor.localY;

            // The browser clamps these values to the actual scrollable image bounds.
            viewport.scrollLeft += imageRect.left + anchor.ratioX * imageRect.width - targetX;
            viewport.scrollTop += imageRect.top + anchor.ratioY * imageRect.height - targetY;
            zoomAnchorRef.current = null;
        });

        return () => window.cancelAnimationFrame(frame);
    }, [zoom, viewportSize.width, viewportSize.height]);

    const handleWheel = useCallback((event) => {
        if (event.target instanceof Element && event.target.closest("[data-image-viewer-controls]")) return;
        if (event.cancelable) event.preventDefault();

        const factor = Math.exp(-event.deltaY * 0.0015);
        zoomToPoint(zoom * factor, event.clientX, event.clientY);
    }, [zoom, zoomToPoint]);

    const beginPan = useCallback((event) => {
        dragRef.current = {
            pointerId: event.pointerId,
            pointerType: event.pointerType,
            x: event.clientX,
            y: event.clientY,
        };
        setIsPanning(true);
    }, []);

    const handlePointerDown = useCallback((event) => {
        if (event.target instanceof Element && event.target.closest("button, input, select")) return;
        const viewport = viewportRef.current;
        if (!viewport) return;

        if (event.pointerType === "mouse" || event.pointerType === "pen") {
            if (event.button !== 0 || zoom <= 1) return;
            if (event.cancelable) event.preventDefault();
            beginPan(event);
            try {
                viewport.setPointerCapture(event.pointerId);
            } catch {
                // The window-level pointer listener below is the fallback.
            }
            return;
        }

        if (event.pointerType !== "touch") return;

        const pointers = pointersRef.current;
        pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
        try {
            viewport.setPointerCapture(event.pointerId);
        } catch {
            // The window-level pointer listener below is the fallback.
        }

        if (pointers.size === 1) {
            // One finger pans an already-zoomed image. Two fingers can pinch at any zoom.
            dragRef.current = null;
            if (zoom > 1) beginPan(event);
        } else if (pointers.size === 2) {
            dragRef.current = null;
            setIsPanning(false);
            const [{x: x1, y: y1}, {x: x2, y: y2}] = Array.from(pointers.values());
            pinchRef.current = {
                distance: Math.max(1, Math.hypot(x2 - x1, y2 - y1)),
                zoom,
            };
        }
    }, [beginPan, zoom]);

    const handlePointerMove = useCallback((event) => {
        const viewport = viewportRef.current;
        if (!viewport) return;

        if (event.pointerType === "touch") {
            const pointers = pointersRef.current;
            if (!pointers.has(event.pointerId)) return;
            pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});

            if (pointers.size >= 2 && pinchRef.current) {
                const [{x: x1, y: y1}, {x: x2, y: y2}] = Array.from(pointers.values());
                const distance = Math.max(1, Math.hypot(x2 - x1, y2 - y1));
                const midpointX = (x1 + x2) / 2;
                const midpointY = (y1 + y2) / 2;
                const nextZoom = pinchRef.current.zoom * (distance / pinchRef.current.distance);
                zoomToPoint(nextZoom, midpointX, midpointY);
                return;
            }
        }

        const drag = dragRef.current;
        if (!drag || drag.pointerId !== event.pointerId) return;
        if (drag.pointerType !== event.pointerType) return;
        if ((event.pointerType === "mouse" || event.pointerType === "pen") && event.buttons === 0) {
            dragRef.current = null;
            setIsPanning(false);
            return;
        }

        if (event.cancelable) event.preventDefault();

        // Apply each movement from the last pointer position. This keeps panning
        // responsive when the image reaches a scroll boundary and the user reverses.
        const deltaX = event.clientX - drag.x;
        const deltaY = event.clientY - drag.y;
        viewport.scrollLeft -= deltaX;
        viewport.scrollTop -= deltaY;
        drag.x = event.clientX;
        drag.y = event.clientY;
    }, [zoomToPoint]);

    const finishPointer = useCallback((event) => {
        if (event.pointerType === "mouse" || event.pointerType === "pen") {
            if (dragRef.current?.pointerId === event.pointerId) {
                dragRef.current = null;
                setIsPanning(false);
            }
            return;
        }
        if (event.pointerType !== "touch") return;

        const pointers = pointersRef.current;
        pointers.delete(event.pointerId);
        pinchRef.current = null;

        if (pointers.size === 1 && zoom > 1) {
            const [pointerId, point] = Array.from(pointers.entries())[0];
            dragRef.current = {
                pointerId,
                pointerType: "touch",
                x: point.x,
                y: point.y,
            };
            setIsPanning(true);
        } else {
            dragRef.current = null;
            setIsPanning(false);
        }
    }, [zoom]);

    // Listen at window level so dragging keeps working if the pointer leaves the
    // viewport or pointer capture is unavailable in an embedded browser.
    useEffect(() => {
        const onMove = (event) => handlePointerMove(event);
        const onEnd = (event) => finishPointer(event);
        window.addEventListener("pointermove", onMove, {passive: false});
        window.addEventListener("pointerup", onEnd);
        window.addEventListener("pointercancel", onEnd);
        return () => {
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onEnd);
            window.removeEventListener("pointercancel", onEnd);
        };
    }, [finishPointer, handlePointerMove]);

    const fitScale = naturalSize && viewportSize.width > 0 && viewportSize.height > 0
        ? Math.min(
            1,
            Math.max(1, viewportSize.width - 48) / naturalSize.width,
            Math.max(1, viewportSize.height - 48) / naturalSize.height,
        )
        : 1;
    const imageWidth = naturalSize ? Math.max(1, naturalSize.width * fitScale * zoom) : undefined;
    const imageHeight = naturalSize ? Math.max(1, naturalSize.height * fitScale * zoom) : undefined;

    const zoomFromControls = useCallback((nextZoom) => {
        const viewport = viewportRef.current;
        if (!viewport) return;
        const rect = viewport.getBoundingClientRect();
        zoomToPoint(nextZoom, rect.left + viewport.clientWidth / 2, rect.top + viewport.clientHeight / 2);
    }, [zoomToPoint]);

    return <div
        ref={viewportRef}
        className={`relative flex h-full min-h-0 w-full overflow-auto bg-[#0d100e] ${isPanning ? "cursor-grabbing" : zoom > 1 ? "cursor-grab" : "cursor-default"}`}
        onWheel={handleWheel}
        onScroll={event => {
            const viewport = event.currentTarget;
            if (!loaded || !resumeAppliedRef.current || resumeRestoringRef.current || !onResumeStateChange) return;
            const maxX = Math.max(0, viewport.scrollWidth - viewport.clientWidth);
            const maxY = Math.max(0, viewport.scrollHeight - viewport.clientHeight);
            onResumeStateChange({
                kind: "image",
                zoom,
                scroll_x: maxX > 0 ? viewport.scrollLeft / maxX : 0,
                scroll_y: maxY > 0 ? viewport.scrollTop / maxY : 0,
            });
        }}
        onPointerDown={handlePointerDown}
        onLostPointerCapture={finishPointer}
        style={{touchAction: "none", overscrollBehavior: "contain", WebkitOverflowScrolling: "touch", userSelect: "none", WebkitUserSelect: "none"}}
        aria-label="Image viewer. Scroll to zoom, drag to pan, or pinch on a touch screen."
    >
        <div className="flex h-max min-h-full w-max min-w-full items-center justify-center p-3 sm:p-6">
            {!loaded && <div className="absolute inset-0 z-10 pointer-events-none flex items-center justify-center">
                <PreviewMessage message="Loading image…"/>
            </div>}
            <img
                ref={imageRef}
                src={src}
                alt={fileName || "Image preview"}
                draggable={false}
                onLoad={(event) => {
                    setNaturalSize({width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight});
                    setLoaded(true);
                }}
                onError={onError}
                style={{
                    width: imageWidth ? `${imageWidth}px` : "auto",
                    height: imageHeight ? `${imageHeight}px` : "auto",
                    maxWidth: "none",
                    maxHeight: "none",
                    opacity: loaded ? 1 : 0,
                }}
                className="block shrink-0 select-none object-contain"
            />
        </div>

        {loaded && <div data-image-viewer-controls className="absolute right-3 top-3 z-20 flex items-center gap-1 rounded-lg border border-[#304236] bg-[#121a15]/95 p-1 text-[#e7eee9] shadow-lg backdrop-blur">
            <button type="button" onClick={() => zoomFromControls(zoom / 1.2)}
                    disabled={zoom <= 0.25} aria-label="Zoom out" title="Zoom out"
                    className="flex h-8 w-8 items-center justify-center rounded-md text-[#c5d0c8] transition-colors hover:bg-white/10 hover:text-white disabled:opacity-35">
                <span className="material-symbols-outlined text-[19px]" aria-hidden="true">remove</span>
            </button>
            <button type="button" onClick={() => zoomFromControls(1)} aria-label="Reset image zoom" title="Reset zoom"
                    className="min-w-12 rounded-md px-1 text-xs tabular-nums hover:bg-white/10">
                {Math.round(zoom * 100)}%
            </button>
            <button type="button" onClick={() => zoomFromControls(zoom * 1.2)}
                    disabled={zoom >= 5} aria-label="Zoom in" title="Zoom in"
                    className="flex h-8 w-8 items-center justify-center rounded-md text-[#c5d0c8] transition-colors hover:bg-white/10 hover:text-white disabled:opacity-35">
                <span className="material-symbols-outlined text-[19px]" aria-hidden="true">add</span>
            </button>
        </div>}
    </div>;
}

/**
 * A custom StoreLimitless-themed audio player with keyboard-friendly controls.
 * The native audio element is retained for decoding and streaming, but its browser UI
 * is replaced by consistent in-app controls.
 */
function AudioFilePlayer({src, fileName, description, onError, resumeAt = 0, activityFileId = null}) {
    const audioRef = useRef(null);
    const audioStartedRef = useRef(false);
    const audioResumeAppliedRef = useRef(false);
    const audioSessionRef = useRef({fileId:activityFileId,src});
    const activityTokenRef = useRef(getToken());
    const lastAudioPositionRef = useRef(null);
    const [playing, setPlaying] = useState(false);
    const [currentTime, setCurrentTime] = useState(0);
    const [duration, setDuration] = useState(0);
    const durationHint = storedDuration(description);
    const displayedDuration = duration > 0 ? duration : durationHint?.seconds || 0;
    const [volume, setVolume] = useState(1);
    const [muted, setMuted] = useState(false);
    const [playbackRate, setPlaybackRate] = useState(1);

    const progress = duration > 0 ? Math.max(0, Math.min(100, (currentTime / duration) * 100)) : 0;

    const saveAudioPosition = useCallback((finished = false) => {
        const audio = audioRef.current;
        const token = activityTokenRef.current;
        if (!activityFileId || audioSessionRef.current.fileId !== activityFileId || audioSessionRef.current.src !== src ||
            !audio || !audioStartedRef.current || !token || token !== getToken()) return;
        const length = Number(audio.duration);
        const position = finished ? 0 : Number(audio.currentTime);
        if (!Number.isFinite(length) || length <= 0 || !Number.isFinite(position) || position < 0) return;
        if (lastAudioPositionRef.current !== null && Math.abs(lastAudioPositionRef.current - position) < 0.5 && !finished) return;
        lastAudioPositionRef.current = position;
        void queuePlaybackCheckpoint(activityFileId, {position_seconds:position,duration_seconds:length}, token).catch(() => {
            if (lastAudioPositionRef.current === position) lastAudioPositionRef.current = null;
        });
    }, [activityFileId, src]);

    useEffect(() => {
        audioSessionRef.current = {fileId:activityFileId,src};
        audioStartedRef.current = false;
        audioResumeAppliedRef.current = false;
        lastAudioPositionRef.current = null;
        activityTokenRef.current = getToken();
        setCurrentTime(0);
        setDuration(0);
        setPlaying(false);
        const audio = audioRef.current;
        if (audio) {
            audio.pause();
            try { audio.currentTime = 0; } catch { /* Metadata may not be available yet. */ }
        }
    }, [activityFileId, resumeAt, src]);

    useEffect(() => {
        if (!playing || !activityFileId) return undefined;
        const timer = window.setInterval(() => saveAudioPosition(), 15000);
        const onHidden = () => {
            if (document.visibilityState === "hidden") saveAudioPosition();
        };
        window.addEventListener("pagehide", saveAudioPosition);
        document.addEventListener("visibilitychange", onHidden);
        return () => {
            window.clearInterval(timer);
            window.removeEventListener("pagehide", saveAudioPosition);
            document.removeEventListener("visibilitychange", onHidden);
            saveAudioPosition();
        };
    }, [activityFileId, playing, saveAudioPosition]);

    const togglePlayback = useCallback(() => {
        const audio = audioRef.current;
        if (!audio) return;
        if (audio.paused) {
            audioStartedRef.current = true;
            void audio.play().catch(() => {});
        } else {
            audio.pause();
        }
    }, []);

    const handleSeek = useCallback((event) => {
        const audio = audioRef.current;
        if (!audio || !Number.isFinite(audio.duration)) return;
        const nextTime = Number(event.target.value);
        audio.currentTime = Math.max(0, Math.min(audio.duration, nextTime));
        setCurrentTime(audio.currentTime);
    }, []);

    const handleVolume = useCallback((event) => {
        const nextVolume = Math.max(0, Math.min(1, Number(event.target.value)));
        setVolume(nextVolume);
        setMuted(nextVolume === 0);
        if (audioRef.current) {
            audioRef.current.volume = nextVolume;
            audioRef.current.muted = nextVolume === 0;
        }
    }, []);

    const toggleMute = useCallback(() => {
        const audio = audioRef.current;
        const nextMuted = audio ? !audio.muted : !muted;
        if (audio) audio.muted = nextMuted;
        setMuted(nextMuted);
    }, [muted]);

    const changePlaybackRate = useCallback((event) => {
        const nextRate = Number(event.target.value);
        setPlaybackRate(nextRate);
        if (audioRef.current) audioRef.current.playbackRate = nextRate;
    }, []);

    return <div className="audio-preview-card w-full max-w-3xl overflow-hidden rounded-2xl border border-[#29392f] bg-[#151c17] shadow-[0_16px_48px_rgba(0,0,0,0.3)]">
        <div className="audio-preview-header flex items-center gap-4 border-b border-[#29392f] bg-gradient-to-r from-[#17231b] to-[#151c17] px-5 py-5 sm:px-7">
            <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-xl border border-[#3ecf8e]/25 bg-[#3ecf8e]/10 text-[#3ecf8e]">
                <span className="material-symbols-outlined text-[30px]" aria-hidden="true">graphic_eq</span>
            </div>
            <div className="min-w-0 flex-1">
                <p className="mb-1 text-[10px] font-semibold uppercase tracking-[0.16em] text-[#70a88b]">Audio preview</p>
                <h2 className="break-all text-sm font-semibold leading-5 text-[#f3f7f4]">{fileName || "Audio file"}</h2>
                <p className="mt-1 text-xs text-[#89988e]">StoreLimitless media player</p>
            </div>
        </div>

        <div className="audio-preview-body px-5 py-5 sm:px-7">
            <audio
                ref={audioRef}
                src={src}
                preload="metadata"
                onLoadedMetadata={(event) => {
                    const audio = event.currentTarget;
                    const length = Number.isFinite(audio.duration) ? audio.duration : 0;
                    setDuration(length);
                    audio.volume = volume;
                    audio.muted = muted;
                    audio.playbackRate = playbackRate;
                    if (!audioResumeAppliedRef.current && length > 0) {
                        const target = Number(resumeAt);
                        if (Number.isFinite(target) && target > 0 && target < length) {
                            try { audio.currentTime = target; setCurrentTime(target); } catch { /* Seek once audio metadata is ready. */ }
                        }
                        audioResumeAppliedRef.current = true;
                    }
                }}
                onDurationChange={(event) => setDuration(Number.isFinite(event.currentTarget.duration) ? event.currentTarget.duration : 0)}
                onTimeUpdate={(event) => setCurrentTime(event.currentTarget.currentTime || 0)}
                onSeeked={() => saveAudioPosition()}
                onPlay={() => { audioStartedRef.current = true; setPlaying(true); }}
                onPause={() => { setPlaying(false); saveAudioPosition(); }}
                onEnded={() => { setPlaying(false); saveAudioPosition(true); }}
                onVolumeChange={(event) => {
                    setVolume(event.currentTarget.volume);
                    setMuted(event.currentTarget.muted);
                }}
                onError={onError}
                className="sr-only"
                aria-label={`Audio playback for ${fileName || "audio file"}`}
            />

            <div className="mb-2 flex items-center justify-between text-[11px] tabular-nums text-[#9ba99f]">
                <span>{formatMediaTime(currentTime)}</span>
                <span>{displayedDuration ? (duration <= 0 && durationHint?.estimated ? "~" : "") + formatMediaTime(displayedDuration) : "--:--"}</span>
            </div>
            <input
                type="range"
                min="0"
                max={duration || 0}
                step="0.01"
                value={Math.min(currentTime, duration || 0)}
                onChange={handleSeek}
                disabled={!duration}
                aria-label="Audio progress"
                style={{background: `linear-gradient(to right, #3ecf8e ${progress}%, var(--sl-audio-track, #344238) ${progress}%)`}}
                className="mb-5 h-1.5 w-full cursor-pointer appearance-none rounded-full accent-[#3ecf8e] disabled:cursor-wait"
            />

            <div className="flex flex-wrap items-center gap-3">
                <button type="button" onClick={togglePlayback} aria-label={playing ? "Pause audio" : "Play audio"}
                        className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-[#168452] text-white shadow-[0_4px_18px_rgba(62,207,142,0.18)] transition-colors hover:bg-[#1b9a61] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#3ecf8e]">
                    <span className="material-symbols-outlined text-[26px]" aria-hidden="true">{playing ? "pause" : "play_arrow"}</span>
                </button>
                <span className="min-w-0 flex-1 text-xs font-medium text-[#c2cec6]">{playing ? "Now playing" : currentTime > 0 && currentTime < duration ? "Playback paused" : "Ready to play"}</span>

                <div className="flex items-center gap-2">
                    <button type="button" onClick={toggleMute} aria-label={muted || volume === 0 ? "Unmute audio" : "Mute audio"}
                            className="audio-volume-button flex h-9 w-9 items-center justify-center rounded-lg text-[#aebbb2] transition-colors hover:bg-white/5 hover:text-white">
                        <span className="material-symbols-outlined text-[20px]" aria-hidden="true">{muted || volume === 0 ? "volume_off" : "volume_up"}</span>
                    </button>
                    <input
                        type="range"
                        min="0"
                        max="1"
                        step="0.01"
                        value={muted ? 0 : volume}
                        onChange={handleVolume}
                        aria-label="Audio volume"
                        className="w-20 cursor-pointer accent-[#3ecf8e]"
                    />
                </div>

                <label className="flex items-center gap-2 text-[11px] text-[#9ba99f]">
                    <span>Speed</span>
                    <select value={playbackRate} onChange={changePlaybackRate}
                            className="audio-playback-rate h-8 rounded-md border border-[#35473b] bg-[#101712] px-2 text-xs text-[#e7eee9] outline-none focus:border-[#3ecf8e]">
                        {[0.5, 0.75, 1, 1.25, 1.5, 2].map((rate) => <option key={rate} value={rate}>{rate}×</option>)}
                    </select>
                </label>
            </div>
        </div>
        <div className="audio-preview-footer border-t border-[#29392f] bg-[#111813] px-5 py-2.5 text-center text-[11px] text-[#849188] sm:px-7">
            Playback depends on the audio codec supported by your browser.
        </div>
    </div>;
}

/**
 * Render an image, in-app PDF, or audio preview from a signed stream URL.
 * Inactive persistent viewer instances release their preview resources and obtain a
 * fresh URL when reopened. This prevents a hidden PDF canvas from becoming stale.
 * @param {{fileId: string, navigate: Function, type: "image" | "pdf" | "audio", fileName?: string, active?: boolean}} props
 */
/**
 * Render an image, in-app PDF, or audio preview from a signed stream URL.
 * Image formats are displayed as contained media so the full photo remains visible.
 * @param {{fileId: string, navigate: Function, type: "image" | "pdf" | "audio", fileName?: string}} props
 */
export function MediaPreview({fileId, navigate, type, publicToken, fileName, description, active = true, resumeState, onResumeStateChange, resumeAt = 0, activityFileId = null}) {
    const [streamUrl, setStreamUrl] = useState("");
    const [error, setError] = useState("");

    useEffect(() => {
        let cancelled = false;
        const controller = new AbortController();
        setStreamUrl("");
        setError("");

        if (!active) return () => { cancelled = true; };

        (async () => {
            try {
                const url = await getPreviewUrl(fileId, publicToken, controller.signal);
                if (!cancelled) setStreamUrl(url);
            } catch (err) {
                if (!cancelled) {
                    const message = err instanceof Error ? err.message : "Could not open this file.";
                    setError(message);
                    if (message.includes("session has expired")) navigate("/");
                }
            }
        })();

        return () => {
            cancelled = true;
            controller.abort();
        };
    }, [active, fileId, navigate, publicToken]);

    if (!active) return null;
    if (error) return <PreviewMessage message={error}/>;
    if (type === "pdf") return <PDFDocumentViewer streamUrl={streamUrl} fileName={fileName} description={description} resumeState={resumeState} onResumeStateChange={onResumeStateChange}/>;
    if (!streamUrl) return <PreviewMessage message={type === "audio" && storedDuration(description) ? "Preparing audio… 0:00 / " + description : "Preparing preview…"}/>;

    if (type === "image") return <ImageFilePreview
        src={streamUrl}
        fileName={fileName}
        resumeState={resumeState}
        onResumeStateChange={onResumeStateChange}
        onError={() => setError("This image could not be displayed. Your browser may not support this image format.")}
    />;

    return <div className="flex h-full min-h-0 w-full items-center justify-center bg-[#0d100e] px-4 py-8 sm:px-6">
        <AudioFilePlayer
            src={streamUrl}
            fileName={fileName}
            description={description}
            resumeAt={resumeAt}
            activityFileId={activityFileId}
            onError={() => setError("This audio file could not be played. Your browser may not support its audio codec or container format.")}
        />
    </div>;
}
