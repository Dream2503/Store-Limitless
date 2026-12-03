import {useCallback, useEffect, useEffectEvent, useMemo, useRef, useState} from "react";
import {useLocation, useNavigate} from "react-router-dom";
import FileContentPreview, {MediaPreview} from "./FileContentPreview.jsx";
import {updateFileActivity, queuePlaybackCheckpoint, waitForPlaybackCheckpoint} from "./LibraryModal.jsx";
import {loadMovi, moviTrackGroups, createMoviTransport} from "./moviVideoEngine.js";
import {endAuthSession, folderPathToRoute, getFileKind, getToken} from "../utils.js";
import {API_URL, publicMediaUrl, publicShareUrl} from "../../../api.js";
import {DASHBOARD_SELECTION_STORAGE_KEY} from "../constants.js";
import {ThemeToggle} from "../../../ThemeContext.jsx";
import {fullscreenExitDistance, fullscreenPreviewDistance, fullscreenSwipe, fullscreenTopEdge, inlineVideoRect, interpolateVideoRect, videoSwipeProgress} from "../mobileGestures.js";
import {subtitleLayout, positionDefaultCues} from "./subtitleLayout.js";
import {DEFAULT_VIDEO_ASPECT, inlinePlayerHeight, validVideoAspect, videoLayout} from "./videoLayout.js";
import {describeVideoError, checkMatroskaStream} from "./videoPlaybackErrors.js";
import {attachBrowserMatroskaPlayer, isMatroskaVideo, mapDetectedSourceTracks, readNativeVideoTracks, selectNativeVideoTrack} from "./browserVideoTracks.js";

/**
 * Keep video filenames on one line and scroll them like a station ticker only
 * when the available toolbar width is too small to show the whole name.
 */
function VideoTitleMarquee({name}) {
    const viewportRef = useRef(null);
    const textRef = useRef(null);
    const [overflow, setOverflow] = useState(false);
    const [duration, setDuration] = useState(12);

    useEffect(() => {
        const viewport = viewportRef.current;
        const text = textRef.current;
        if (!viewport || !text) return undefined;

        const measure = () => {
            const viewportWidth = viewport.clientWidth;
            const textWidth = text.scrollWidth;
            const needsMarquee = viewportWidth > 0 && textWidth > viewportWidth + 1;

            setOverflow((current) => current === needsMarquee ? current : needsMarquee);
            if (needsMarquee) {
                // Keep a comfortable, readable ticker speed even for very long names.
                setDuration(Math.max(9, Math.min(42, textWidth / 38)));
            }
        };

        measure();
        const resizeObserver = typeof ResizeObserver !== "undefined"
            ? new ResizeObserver(measure)
            : null;
        resizeObserver?.observe(viewport);
        resizeObserver?.observe(text);
        window.addEventListener("resize", measure);
        const frame = window.requestAnimationFrame(measure);

        return () => {
            resizeObserver?.disconnect();
            window.removeEventListener("resize", measure);
            window.cancelAnimationFrame(frame);
        };
    }, [name]);

    return (
        <h1
            ref={viewportRef}
            className="view-file-title-viewport min-w-0 flex-1 text-sm font-medium leading-5"
            title={name}
            aria-label={name}
        >
            <div
                className={`view-file-title-track${overflow ? " is-scrolling" : ""}`}
                style={overflow ? {"--view-file-title-duration": `${duration}s`} : undefined}
            >
                <span ref={textRef} className="view-file-title-text">{name}</span>
                {overflow && <span className="view-file-title-text" aria-hidden="true">{name}</span>}
            </div>
        </h1>
    );
}

async function copyTextToClipboard(value) {
    try {
        if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(value);
            return true;
        }
    } catch {
        // Fall back for non-secure origins or clipboard permission failures.
    }

    const textArea = document.createElement("textarea");
    textArea.value = value;
    textArea.setAttribute("readonly", "");
    Object.assign(textArea.style, {
        position: "fixed",
        opacity: "0",
        pointerEvents: "none",
    });
    document.body.appendChild(textArea);
    textArea.select();

    try {
        return document.execCommand("copy");
    } catch {
        return false;
    } finally {
        textArea.remove();
    }
}

/**
 * @typedef {{name: string}} PreviewFile
 */
/**
 * @typedef {Object} VideoPlayerProps
 * @property {PreviewFile} file
 * @property {string} streamUrl
 * @property {string} [heightClass]
 * @property {(fullscreen: boolean) => void} [onFullscreenChange]
 */
/** @typedef {{streamUrl: string}} VideoSource */


/**
 * Play the original stored file directly with lightweight custom controls.
 * @param {VideoPlayerProps} props
 * @returns {import("react").ReactElement}
 */
const PLAYER_STYLES = ".ytp-player{--accent:#3ecf8e;position:relative;isolation:isolate;display:block;width:100%;max-height:100%;aspect-ratio:16/9;overflow:hidden;border-radius:12px;background:#000;color:#fff;font-family:Roboto,Arial,system-ui,sans-serif;user-select:none;outline:none;box-shadow:0 12px 38px #0003;margin:auto}.ytp-player:focus-visible{outline:2px solid #fff;outline-offset:3px}.ytp-player:fullscreen,.ytp-player:-webkit-full-screen{width:100vw;height:100vh;max-height:none;max-width:none;aspect-ratio:auto;border-radius:0;margin:0}.ytp-video{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:#000;cursor:pointer}.ytp-controls{position:absolute;z-index:20;inset:auto 0 0;padding:24px 12px 8px;background:linear-gradient(0deg,rgba(0,0,0,.94),rgba(0,0,0,.66) 42%,transparent);opacity:1;transition:opacity .22s ease;pointer-events:auto}.ytp-controls-hidden .ytp-controls{opacity:0;pointer-events:none}.ytp-controls-hidden,.ytp-controls-hidden .ytp-video{cursor:none}.ytp-controls-row{display:flex;align-items:center;gap:8px;min-width:0}.ytp-button{width:34px;height:34px;flex:0 0 auto;display:inline-flex;align-items:center;justify-content:center;border:0;border-radius:4px;color:#fff;background:transparent;cursor:pointer;transition:background .16s ease;outline:none;padding:0}.ytp-button:hover{background:#3ecf8e1a}.ytp-button:focus-visible{outline:2px solid #3ecf8e;outline-offset:2px}.ytp-button:disabled{opacity:.35;cursor:not-allowed}.ytp-volume{display:flex;align-items:center;gap:2px;flex:0 0 auto}.ytp-volume-slider{width:0;max-width:0;opacity:0;overflow:hidden;accent-color:#fff;transition:width .18s ease,max-width .18s ease,opacity .18s ease;cursor:pointer;height:3px}.ytp-volume:hover .ytp-volume-slider,.ytp-volume:focus-within .ytp-volume-slider,.ytp-player.ytp-volume-expanded .ytp-volume-slider{width:68px;max-width:68px;opacity:1}.ytp-time{font-size:12px;white-space:nowrap;color:#eee;font-variant-numeric:tabular-nums;margin-left:2px}.ytp-spacer{flex:1 1 auto;min-width:3px}.ytp-progress{position:relative;height:14px;margin:0 5px 7px;display:flex;align-items:center;cursor:pointer;touch-action:none;outline:none}.ytp-track{position:absolute;inset-inline:0;height:3px;background:#ffffff47;transition:height .12s ease}.ytp-progress:hover .ytp-track,.ytp-progress:focus-visible .ytp-track,.ytp-progress.ytp-dragging .ytp-track{height:5px}.ytp-buffered,.ytp-played{position:absolute;left:0;top:0;height:100%;pointer-events:none}.ytp-buffered{background:#ffffff85}.ytp-played{background:var(--accent)}.ytp-knob{position:absolute;top:50%;width:12px;height:12px;border-radius:50%;background:var(--accent);transform:translate(-50%,-50%) scale(0);transition:transform .12s ease;pointer-events:none}.ytp-progress:hover .ytp-knob,.ytp-progress:focus-visible .ytp-knob,.ytp-progress.ytp-dragging .ytp-knob{transform:translate(-50%,-50%) scale(1)}.ytp-tooltip{position:absolute;bottom:19px;transform:translateX(-50%);padding:5px 7px;border-radius:3px;background:#101611f5;color:#fff;font-size:12px;white-space:nowrap;box-shadow:0 2px 8px #0008;pointer-events:none;font-variant-numeric:tabular-nums}.ytp-center{position:absolute;z-index:8;left:50%;top:50%;width:66px;height:66px;display:flex;align-items:center;justify-content:center;transform:translate(-50%,-50%);border:1px solid #ffffff36;border-radius:50%;background:#111a;box-shadow:0 4px 24px #0007;backdrop-filter:blur(4px);color:#fff;cursor:pointer;transition:opacity .2s ease,transform .2s ease,background .18s ease;opacity:0}.ytp-center:hover{background:#303030e8;transform:translate(-50%,-50%) scale(1.06)}.ytp-center:focus-visible{opacity:1;outline:2px solid #fff;outline-offset:3px}.ytp-player:not(.ytp-playing) .ytp-center{opacity:1}.ytp-player.ytp-controls-hidden.ytp-playing .ytp-center{pointer-events:none}.ytp-feedback{position:absolute;z-index:12;left:50%;top:50%;transform:translate(-50%,-50%);display:flex;align-items:center;justify-content:center;gap:9px;min-width:80px;min-height:80px;padding:14px;border-radius:50%;background:#0009;box-shadow:0 5px 28px #0005;animation:ytp-feedback 1.05s ease both;pointer-events:none}.ytp-feedback span{font-size:14px;font-weight:600;white-space:nowrap}.ytp-seek{position:absolute;z-index:10;top:50%;transform:translateY(-50%);width:30%;min-width:90px;height:42%;display:flex;align-items:center;justify-content:center;gap:8px;border-radius:50%;background:radial-gradient(ellipse at center,#0009 0,transparent 72%);pointer-events:none;animation:ytp-feedback .78s ease both}.ytp-seek.left{left:2%}.ytp-seek.right{right:2%}.ytp-seek span{font-size:15px;font-weight:600;text-shadow:0 2px 4px #000}.ytp-spinner{position:absolute;z-index:11;left:50%;top:50%;width:44px;height:44px;margin:-22px;border:4px solid #ffffff36;border-top-color:#fff;border-radius:50%;animation:ytp-spin .8s linear infinite;pointer-events:none}.ytp-modal-backdrop{position:absolute;z-index:50;inset:0;display:flex;align-items:center;justify-content:center;padding:16px;background:#000b;backdrop-filter:blur(3px)}.ytp-modal{width:min(590px,100%);max-height:90%;overflow:auto;padding:18px 20px;border:1px solid #ffffff20;border-radius:12px;background:#111713;color:#fff;box-shadow:0 16px 50px #000a}.ytp-modal-header{display:flex;align-items:center;justify-content:space-between;gap:14px;margin-bottom:13px}.ytp-modal-title{font-size:18px;font-weight:600}.ytp-shortcuts{display:grid;grid-template-columns:1fr 1fr;gap:0 24px}.ytp-shortcut{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:9px 0;border-bottom:1px solid #ffffff12;font-size:12px;color:#e6e6e6}.ytp-keys{display:flex;gap:4px;flex:0 0 auto}.ytp-keys kbd{min-width:23px;padding:4px 6px;border:1px solid #ffffff2e;border-radius:4px;background:#ffffff12;color:#fff;text-align:center;font:600 11px Roboto,Arial,sans-serif}@keyframes ytp-spin{to{transform:rotate(360deg)}}@keyframes ytp-feedback{0%{opacity:0;scale:.88}16%{opacity:1;scale:1}68%{opacity:1;scale:1}100%{opacity:0;scale:1.04}}@media(max-width:560px){.ytp-player{border-radius:7px}.ytp-controls{padding:21px 6px 5px}.ytp-controls-row{gap:2px}.ytp-button{width:30px;height:32px}.ytp-time{font-size:10px;margin-left:1px}.ytp-volume-slider{width:44px;max-width:44px;opacity:1}.ytp-volume:hover .ytp-volume-slider,.ytp-volume:focus-within .ytp-volume-slider,.ytp-player.ytp-volume-expanded .ytp-volume-slider{width:44px;max-width:44px}.ytp-center{width:56px;height:56px}.ytp-feedback{min-width:68px;min-height:68px}.ytp-shortcuts{grid-template-columns:1fr}.ytp-modal{padding:14px}.ytp-progress{margin-inline:3px}}@media(max-width:390px){.ytp-time{display:none}.ytp-controls-row{gap:1px}.ytp-volume-slider{width:34px;max-width:34px}.ytp-volume:hover .ytp-volume-slider,.ytp-volume:focus-within .ytp-volume-slider,.ytp-player.ytp-volume-expanded .ytp-volume-slider{width:34px;max-width:34px}.ytp-button{width:28px}}@media(prefers-reduced-motion:reduce){.ytp-player *{animation-duration:.01ms!important;transition-duration:.01ms!important}}";

const PLAYER_SPEED_OPTIONS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];

const viewportRect = () => ({left:0, top:0, width:window.innerWidth, height:window.innerHeight});
const readRect = (element) => {
    const rect = element?.getBoundingClientRect();
    return rect && rect.width > 0 && rect.height > 0
        ? {left:rect.left, top:rect.top, width:rect.width, height:rect.height} : null;
};

export function VideoPlayer({file, streamUrl, active = true, onFullscreenChange, activityFileId = null, resumeAt = 0}) {
    const wrapRef = useRef(null);
    const stageRef = useRef(null);
    const pictureRef = useRef(null);
    const controlsRef = useRef(null);
    const aspectRef = useRef(DEFAULT_VIDEO_ASPECT);
    const motionRef = useRef({frame: 0, rect: null, busy: false, inline: null, sequence: 0});
    const videoRef = useRef(null);
    const moviCanvasRef = useRef(null);
    const moviSubtitleRef = useRef(null);
    const moviTransportRef = useRef(null);
    const moviPlayerRef = useRef(null);
    const [moviFailedFor, setMoviFailedFor] = useState("");
    const progressRef = useRef(null);
    const controlsTimerRef = useRef(null);
    const feedbackTimerRef = useRef(null);
    const seekTimerRef = useRef(null);
    const clickTimerRef = useRef(null);
    const ignoreClickTimerRef = useRef(null);
    const lastTouchTapRef = useRef({side: "", time: 0});
    const lastTouchPointerAtRef = useRef(0);
    const surfaceTouchRef = useRef(null);
    const longPressTimerRef = useRef(null);
    const longPressActiveRef = useRef(false);
    const longPressOriginalRateRef = useRef(null);
    const longPressPointerIdRef = useRef(null);
    const spaceHoldTimerRef = useRef(null);
    const spaceKeyDownRef = useRef(false);
    const spaceHoldActiveRef = useRef(false);
    const spaceHoldOriginalRateRef = useRef(null);
    const ignoreNextClickRef = useRef(false);
    const draggingRef = useRef(false);
    const restorePlaybackRef = useRef(null);
    const nativeCheckpointRef = useRef(null);
    const playbackSnapshotRef = useRef(null);

    const readSavedNumber = (key, fallback, min, max) => {
        try {
            const saved = window.localStorage.getItem(key);
            const value = Number(saved);
            return saved !== null && Number.isFinite(value) ? Math.max(min, Math.min(max, value)) : fallback;
        } catch {
            return fallback;
        }
    };
    const readSavedBoolean = (key, fallback) => {
        try {
            const value = window.localStorage.getItem(key);
            return value === null ? fallback : value === "true";
        } catch {
            return fallback;
        }
    };

    const [playing, setPlaying] = useState(false);
    const [currentTime, setCurrentTime] = useState(0);
    const [duration, setDuration] = useState(0);
    const [volume, setVolume] = useState(() => readSavedNumber("storelimitless-player-volume", 1, 0, 2));
    const volumeRef = useRef(volume);
    const volumeWheelAccumulatorRef = useRef(0);
    const centerFeedbackSequenceRef = useRef(0);
    const [muted, setMuted] = useState(() => readSavedBoolean("storelimitless-player-muted", false));
    const [playbackRate, setPlaybackRate] = useState(() => readSavedNumber("storelimitless-player-speed", 1, 0.25, 2));
    const [fullscreen, setFullscreen] = useState(false);
    const [controlsVisible, setControlsVisible] = useState(true);
    const [hiddenPausedSource, setHiddenPausedSource] = useState(null);
    const [volumeExpanded, setVolumeExpanded] = useState(false);
    const [buffering, setBuffering] = useState(false);
    const [playbackError, setPlaybackError] = useState("");
    const [showShortcuts, setShowShortcuts] = useState(false);
    const [textTracks, setTextTracks] = useState([]);
    const [nativeTracks, setNativeTracks] = useState({audio: [], video: [], text: []});
    const [browserTracks, setBrowserTracks] = useState({audio: [], video: [], text: []});
    const [browserShakaFailedFor, setBrowserShakaFailedFor] = useState("");
    const browserShakaRef = useRef(null);
    const browserShakaDestroyRef = useRef(null);
    const browserShakaReloadRef = useRef(null);
    const browserMatroskaFailureRef = useRef(null);
    const bufferWatchdogRef = useRef(null);
    const bufferWatchdogTimeRef = useRef(0);
    const [trackMenuType, setTrackMenuType] = useState("");
    // Manual hiding is independent of the playback auto-hide timer and native
    // timeline updates. A different source or an error/menu remains accessible.
    const pausedCleanView = !playing && hiddenPausedSource === streamUrl && !playbackError && !showShortcuts && !trackMenuType;
    const [nativeCaptionLines, setNativeCaptionLines] = useState([]);
    const [captionsOn, setCaptionsOn] = useState(false);
    const [captionScale, setCaptionScale] = useState(1);
    const managedSubtitleCues = useRef(new WeakSet());
    const [bufferedPercent, setBufferedPercent] = useState(0);
    const [hoverProgress, setHoverProgress] = useState({x: 0, time: 0, visible: false});
    const [centerFeedback, setCenterFeedback] = useState(null);
    const [seekFeedback, setSeekFeedback] = useState(null);
    const [holdSpeedActive, setHoldSpeedActive] = useState(false);
    const activeSource = streamUrl;
    const [streamCheck, setStreamCheck] = useState(null);
    const nativeBridge = useMemo(() => window.AndroidTransfers, []);
    const isNativeMedia3 = typeof nativeBridge?.openNativeVideo === "function";
    const isAndroidWebView = Boolean(nativeBridge && typeof nativeBridge.downloadFile === "function");
    const matroskaSource = isMatroskaVideo(file?.name);
    const useMovi = Boolean(!isNativeMedia3 && !isAndroidWebView && streamUrl && moviFailedFor !== streamUrl);
    const bridgePlayback = isNativeMedia3 || useMovi;
    const playbackBridge = useMemo(() => {
        if (!useMovi) return nativeBridge;
        return Object.fromEntries(["playNativeVideo", "pauseNativeVideo", "seekNativeVideo", "setNativeVideoVolume", "setNativeVideoPlaybackRate"].map(name =>
            [name, (...args) => moviTransportRef.current?.[name](...args)]));
    }, [nativeBridge, useMovi]);
    const useBrowserShaka = Boolean(!bridgePlayback && matroskaSource && streamUrl && browserShakaFailedFor !== streamUrl);
    const playerTrackGroups = bridgePlayback ? nativeTracks : browserTracks;
    const nativeStateRef = useRef(null);
    const selectedBrowserAudioTrack = browserTracks.audio.find((track) => track.selected)
        || browserTracks.audio[0]
        || null;
    const browserAudioChannelCount = Number(
        selectedBrowserAudioTrack?.sourceTrack?.channels
        || selectedBrowserAudioTrack?.playerTrack?.channelsCount
        || 0
    );

    const syncVideoLayout = useCallback(() => {
        const stage = stageRef.current;
        const wrap = wrapRef.current;
        const picture = pictureRef.current;
        const controls = controlsRef.current;
        if (!stage || !wrap || !picture || !controls) return;
        const parent = wrap.parentElement;
        if (parent && parent.clientWidth > 0 && parent.clientHeight > 0) {
            wrap.style.setProperty("--sl-inline-height", inlinePlayerHeight(
                parent.clientWidth, parent.clientHeight, aspectRef.current) + "px");
        }
        const stageBounds = readRect(stage);
        if (!stageBounds) {
            if (isNativeMedia3) nativeBridge.setNativeVideoBounds?.(0, 0, 0, 0);
            return;
        }
        // Fullscreen must not reserve space for controls, even when visible.
        // Read the actual DOM state, including native fullscreen, so rotation
        // and browser-initiated exits cannot leave stale inline geometry.
        const full = wrap.classList.contains("ytp-native-fullscreen") ||
            (document.fullscreenElement || document.webkitFullscreenElement) === wrap;
        wrap.toggleAttribute("data-fullscreen-layout", full);
        const geometry = videoLayout(stageBounds.width, stageBounds.height, aspectRef.current);
        const {left, top, width, height} = geometry.picture;
        Object.assign(picture.style, {left: left + "px", top: top + "px", width: width + "px", height: height + "px"});
        // The controls are a child of the picture, so their bottom edge follows
        // the fitted image during aspect changes, rotation and swipe animation.
        controls.style.overflowY = controls.scrollHeight > picture.clientHeight + 1 ? "auto" : "visible";
        if (isNativeMedia3) {
            // In fullscreen let Media3 contain the picture inside a black
            // viewport-sized native surface, rather than exposing the app
            // background around the fitted picture.
            const bounds = full
                ? {left: 0, top: 0, width: stageBounds.width, height: stageBounds.height}
                : geometry.picture;
            nativeBridge.setNativeVideoBounds?.(stageBounds.left + bounds.left, stageBounds.top + bounds.top,
                bounds.width, bounds.height);
        }
    }, [isNativeMedia3, nativeBridge]);

    const setVideoAspect = useCallback((ratio) => {
        const next = validVideoAspect(ratio);
        if (Math.abs(aspectRef.current - next) > .0001) {
            aspectRef.current = next;
            syncVideoLayout();
        }
    }, [syncVideoLayout]);

    const applyVideoRect = useCallback((rect) => {
        const stage = stageRef.current;
        const wrap = wrapRef.current;
        if (!stage || !wrap) return;
        motionRef.current.rect = rect;
        if (rect) {
            wrap.dataset.motion = "true";
            Object.assign(stage.style, {position:"fixed", inset:"auto", left:rect.left+"px", top:rect.top+"px",
                width:rect.width+"px", height:rect.height+"px"});
        } else {
            delete wrap.dataset.motion;
            for (const name of ["position","inset","left","top","width","height"]) stage.style.removeProperty(name);
        }
        syncVideoLayout();
    }, [syncVideoLayout]);

    const stopVideoMotion = useCallback(() => {
        const motion = motionRef.current;
        motion.sequence++;
        window.cancelAnimationFrame(motion.frame);
        motion.frame = 0;
        motion.busy = false;
        applyVideoRect(null);
    }, [applyVideoRect]);

    const animateVideoRect = useCallback((from, to, done) => {
        const motion = motionRef.current;
        window.cancelAnimationFrame(motion.frame);
        const sequence = ++motion.sequence;
        motion.busy = true;
        const destination = typeof to === "function" ? to : () => to;
        if (!from || !destination() || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
            done();
            return;
        }
        const start = performance.now();
        const step = now => {
            if (sequence !== motion.sequence) return;
            const progress = Math.min(1, (now - start) / 280);
            const next = destination();
            if (!next) { done(); return; }
            applyVideoRect(interpolateVideoRect(from, next, 1 - (1 - progress) ** 3));
            if (progress < 1) motion.frame = window.requestAnimationFrame(step);
            else { motion.frame = 0; done(); }
        };
        applyVideoRect(from);
        motion.frame = window.requestAnimationFrame(step);
    }, [applyVideoRect]);

    // Clear temporary geometry when the viewer closes or the physical screen
    // rotates mid-animation. Do not touch the decoder, media URL or position.
    useEffect(() => {
        if (!active) { stopVideoMotion(); return; }
        const onResize = () => {
            if (motionRef.current.rect && !motionRef.current.busy) {
                surfaceTouchRef.current = null;
                stopVideoMotion();
            }
        };
        window.addEventListener("orientationchange", onResize);
        window.addEventListener("resize", onResize);
        return () => {
            window.removeEventListener("orientationchange", onResize);
            window.removeEventListener("resize", onResize);
            stopVideoMotion();
        };
    }, [active, streamUrl, stopVideoMotion]);

    // Keep the file-view toolbar synchronized with fullscreen state. The
    // Android Media3 bridge updates this state when system fullscreen changes,
    // while the browser path updates it through the standard fullscreen event.
    useEffect(() => {
        onFullscreenChange?.(fullscreen);
        return () => onFullscreenChange?.(false);
    }, [fullscreen, onFullscreenChange]);

    const clearBufferWatchdog = useCallback(() => {
        if (bufferWatchdogRef.current !== null) {
            window.clearTimeout(bufferWatchdogRef.current);
            bufferWatchdogRef.current = null;
        }
    }, []);

    const armBufferWatchdog = useCallback(() => {
        clearBufferWatchdog();
        bufferWatchdogTimeRef.current = videoRef.current?.currentTime || 0;
        bufferWatchdogRef.current = window.setTimeout(() => {
            bufferWatchdogRef.current = null;
            const video = videoRef.current;
            if (!active || !video || video.ended) {
                setBuffering(false);
                return;
            }
            if (video.paused) {
                setBuffering(false);
                setPlaybackError("Playback did not start or resume. Check the connection, then retry playback.");
                return;
            }

            const currentTime = Number(video.currentTime) || 0;
            if (currentTime > bufferWatchdogTimeRef.current + 0.25) {
                // Playback is still progressing. Give the next buffer wait its own window.
                armBufferWatchdog();
                return;
            }

            console.error("StoreLimitless video playback made no progress while buffering.", {
                currentTime,
                readyState: video.readyState,
                networkState: video.networkState,
                source: video.currentSrc || activeSource,
            });
            video.pause();
            setPlaying(false);
            setBuffering(false);
            setPlaybackError("The video stream stopped delivering data for 45 seconds. Check your connection, then retry playback. The retry will resume from the current position.");
        }, 45000);
    }, [active, activeSource, clearBufferWatchdog]);


    // Desktop browsers use Shaka's experimental Matroska path for MKV files.
    // It keeps the original stream, exposes selectable browser-compatible tracks,
    // and retains source tracks as disabled entries when the browser cannot decode them.
    useEffect(() => {
        if (!useBrowserShaka || !active || !streamUrl) return undefined;

        let cancelled = false;
        let destroyController = null;
        setBrowserTracks({audio: [], video: [], text: []});
        setTextTracks([]);
        setCaptionsOn(false);
        setTrackMenuType("");

        const initialize = async () => {
            try {
                setBuffering(true);
                const controller = await attachBrowserMatroskaPlayer(
                    videoRef.current,
                    streamUrl,
                    (tracks) => {
                        if (cancelled) return;
                        setBrowserTracks(tracks);
                        setTextTracks(tracks.text);
                        setCaptionsOn(tracks.text.some((track) => track.selected));
                    },
                    (error) => {
                        if (cancelled) return;
                        console.error("StoreLimitless MKV streaming recovery was exhausted:", error);
                        clearBufferWatchdog();
                        videoRef.current?.pause();
                        setBuffering(false);
                        setPlaying(false);
                        setPlaybackError("The MKV stream could not recover after repeated network retries. Check the connection and retry playback from the current position.");
                    },
                );

                if (cancelled) {
                    await controller.destroy().catch(() => {});
                    return;
                }

                destroyController = controller.destroy;
                browserShakaRef.current = controller.player;
                browserShakaDestroyRef.current = destroyController;
                browserShakaReloadRef.current = controller.reload;
                controller.refreshTracks();
                setPlaybackError("");
                clearBufferWatchdog();
                setBuffering(false);
            } catch (error) {
                if (cancelled) return;
                const failure = {streamUrl, code: Number(error?.code) || 0, tracks: null};
                browserMatroskaFailureRef.current = failure;
                if (failure.code === 4032) {
                    const diagnosticsPromise = error?.trackDiagnosticsPromise;
                    if (diagnosticsPromise && typeof diagnosticsPromise.then === "function") {
                        void diagnosticsPromise.then((tracks) => {
                            // Switching to native fallback intentionally cleans up the Shaka effect.
                            // The separate source lifetime guard still permits its diagnostic result.
                            if (browserMatroskaFailureRef.current !== failure) return;
                            failure.tracks = Array.isArray(tracks) ? tracks : [];
                            const inventory = mapDetectedSourceTracks(failure.tracks);
                            setBrowserTracks(inventory);
                            setTextTracks(inventory.text);
                            setCaptionsOn(inventory.text.some((track) => track.selected));
                            const mediaErrorCode = videoRef.current?.error?.code;
                            if (mediaErrorCode === 3 || mediaErrorCode === 4) {
                                setPlaybackError(current => current ? describeVideoError(mediaErrorCode, {
                                    androidWebView: isAndroidWebView, matroska: true, failure,
                                }) : current);
                            }
                            console.warn("StoreLimitless MKV browser codec compatibility:", failure.tracks.map((track) => ({
                                kind: track.kind,
                                codec: track.codecs || track.codecId || "unknown",
                                supportedByMediaSource: Boolean(track.mseSupported),
                                unsupportedEncoding: Boolean(track.unsupportedEncoding),
                            })));
                        }).catch((diagnosticError) => {
                            console.warn("StoreLimitless could not inspect MKV codecs after Shaka error 4032:", diagnosticError);
                        });
                    }
                    console.warn("Shaka cannot play this MKV with the current browser MediaSource codecs; switching to native HTML video fallback.", {
                        code: 4032,
                        userAgent: navigator.userAgent,
                    });
                } else {
                    console.error("StoreLimitless browser MKV playback failed:", error);
                }
                clearBufferWatchdog();
                setBuffering(false);
                browserShakaRef.current = null;
                browserShakaDestroyRef.current = null;
                browserShakaReloadRef.current = null;
                setBrowserShakaFailedFor(streamUrl);
                setBrowserTracks({audio: [], video: [], text: []});
                setTextTracks([]);
            }
        };

        void initialize();

        return () => {
            cancelled = true;
            clearBufferWatchdog();
            if (destroyController && browserShakaDestroyRef.current === destroyController) {
                browserShakaDestroyRef.current = null;
                browserShakaReloadRef.current = null;
                browserShakaRef.current = null;
            }
            if (destroyController) void destroyController().catch((error) => {
                console.warn("Could not release the browser MKV player:", error);
            });
        };
    }, [active, clearBufferWatchdog, isAndroidWebView, streamUrl, useBrowserShaka]);

    // When Shaka rejects a Matroska codec (4032), let the browser's native
    // demuxer try the original range-stream URL instead of leaving the video
    // element detached with no source.
    useEffect(() => {
        if (!active || bridgePlayback || !matroskaSource || browserShakaFailedFor !== streamUrl) return undefined;
        const video = videoRef.current;
        if (!video) return undefined;
        video.load();
        return undefined;
    }, [active, browserShakaFailedFor, bridgePlayback, matroskaSource, streamUrl]);

    useEffect(() => {
        // Diagnostics may outlive the Shaka engine, but never the source or
        // mounted player that initiated them.
        return () => { browserMatroskaFailureRef.current = null; };
    }, [streamUrl, active]);

    // Apply current settings on session open without restarting playback when
    // the user changes volume, mute, or speed. The reactive effects below
    // continue to synchronize subsequent settings changes.
    const applyInitialNativeSettings = useEffectEvent(() => {
        nativeBridge.setNativeVideoVolume?.(volume, muted);
        nativeBridge.setNativeVideoPlaybackRate?.(playbackRate);
    });

    // The Android Media3 engine supplies video frames and the timeline. React
    // remains responsible for the visible player controls and track menus.
    useEffect(() => {
        if (!isNativeMedia3 || !active || !streamUrl) return undefined;

        const handleNativeState = (event) => {
            const state = event.detail || {};
            const previous = nativeStateRef.current;
            if (Number.isFinite(Number(state.duration))) {
                nativeStateRef.current = state;
                const position = Number(state.currentTime);
                const length = Number(state.duration);
                if (Number.isFinite(position) && length > 0 && position >= 0) {
                    playbackSnapshotRef.current = {currentTime: Math.min(position, length), duration: length};
                    if ((state.ended && !previous?.ended) || (previous?.playWhenReady && state.playWhenReady === false)) {
                        nativeCheckpointRef.current?.(Boolean(state.ended));
                    }
                }
            }
            if (typeof state.videoAspectRatio === "number" && state.videoAspectRatio > 0) setVideoAspect(state.videoAspectRatio);
            if (Number.isFinite(Number(state.currentTime))) {
                setCurrentTime(Math.max(0, Number(state.currentTime)));
            }
            if (Number.isFinite(Number(state.duration))) setDuration(Math.max(0, Number(state.duration)));
            if (Number.isFinite(Number(state.bufferedPercent))) setBufferedPercent(Math.max(0, Math.min(100, Number(state.bufferedPercent))));
            if (typeof state.playing === "boolean") {
                setPlaying(state.playing);
                if (state.playing) setHiddenPausedSource(null);
            }
            if (typeof state.buffering === "boolean") setBuffering(state.buffering);
            if (Number.isFinite(Number(state.volume))) {
                const nextVolume = Math.max(0, Math.min(2, Number(state.volume)));
                volumeRef.current = nextVolume;
                setVolume(nextVolume);
            }
            if (typeof state.muted === "boolean") setMuted(state.muted);
            // Playback speed is React-owned. Do not copy Media3's temporary
            // long-press 2× rate back into the user's persistent speed setting.
            if (typeof state.fullscreen === "boolean") setFullscreen(state.fullscreen);
            if (state.ended) setControlsVisible(true);
        };
        const handleNativeTracks = (event) => {
            const tracks = event.detail || {};
            const normalized = {
                audio: Array.isArray(tracks.audio) ? tracks.audio : [],
                video: Array.isArray(tracks.video) ? tracks.video : [],
                text: Array.isArray(tracks.text) ? tracks.text : [],
            };
            setNativeTracks(normalized);
            setTextTracks(normalized.text);
            setCaptionsOn(normalized.text.some((track) => track.selected));
        };
        const handleNativeCaptions = (event) => {
            const lines = event.detail?.lines;
            setNativeCaptionLines(Array.isArray(lines) ? lines.filter((line) => typeof line === "string" && line.trim()) : []);
        };
        const handleNativeError = (event) => {
            setBuffering(false);
            setPlaybackError(String(event.detail?.message || "Native video playback failed."));
        };

        setNativeTracks({audio: [], video: [], text: []});
        setTextTracks([]);
        setNativeCaptionLines([]);
        setCaptionsOn(false);
        setTrackMenuType("");

        window.addEventListener("storelimitless:native-video-state", handleNativeState);
        window.addEventListener("storelimitless:native-video-tracks", handleNativeTracks);
        window.addEventListener("storelimitless:native-video-captions", handleNativeCaptions);
        window.addEventListener("storelimitless:native-video-error", handleNativeError);
        nativeStateRef.current = null;
        if (typeof nativeBridge.openNativeVideoAt === "function") {
            nativeBridge.openNativeVideoAt(streamUrl, file?.name || "Video", Number.isFinite(resumeAt) && resumeAt > 0 ? resumeAt : 0);
        } else {
            nativeBridge.openNativeVideo(streamUrl, file?.name || "Video");
        }
        applyInitialNativeSettings();

        return () => {
            window.removeEventListener("storelimitless:native-video-state", handleNativeState);
            window.removeEventListener("storelimitless:native-video-tracks", handleNativeTracks);
            window.removeEventListener("storelimitless:native-video-captions", handleNativeCaptions);
            window.removeEventListener("storelimitless:native-video-error", handleNativeError);
            nativeStateRef.current = null;
            nativeBridge.closeNativeVideo?.();
        };
    }, [active, file?.name, isNativeMedia3, nativeBridge, resumeAt, setVideoAspect, streamUrl]);

    useEffect(() => {
        if (!isNativeMedia3) return;
        nativeBridge.setNativeVideoVolume?.(volume, muted);
    }, [isNativeMedia3, muted, nativeBridge, volume]);

    useEffect(() => {
        if (!isNativeMedia3) return;
        nativeBridge.setNativeVideoPlaybackRate?.(playbackRate);
    }, [isNativeMedia3, nativeBridge, playbackRate]);

    useEffect(() => {
        if (!active) return undefined;
        const video = videoRef.current;
        let frame = 0;
        const update = () => {
            if (!bridgePlayback && video?.videoWidth > 0 && video?.videoHeight > 0) {
                aspectRef.current = validVideoAspect(video.videoWidth / video.videoHeight);
            }
            syncVideoLayout();
        };
        const schedule = () => {
            window.cancelAnimationFrame(frame);
            frame = window.requestAnimationFrame(update);
        };
        const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(schedule) : null;
        for (const element of [wrapRef.current?.parentElement, stageRef.current, controlsRef.current]) {
            if (element) observer?.observe(element);
        }
        video?.addEventListener("loadedmetadata", schedule);
        video?.addEventListener("resize", schedule);
        window.addEventListener("resize", schedule);
        window.addEventListener("scroll", schedule, true);
        const interval = window.setInterval(schedule, 500);
        schedule();
        return () => {
            observer?.disconnect();
            video?.removeEventListener("loadedmetadata", schedule);
            video?.removeEventListener("resize", schedule);
            window.removeEventListener("resize", schedule);
            window.removeEventListener("scroll", schedule, true);
            window.clearInterval(interval);
            window.cancelAnimationFrame(frame);
            if (isNativeMedia3) nativeBridge.setNativeVideoBounds?.(0, 0, 0, 0);
        };
    }, [active, isNativeMedia3, nativeBridge, streamUrl, syncVideoLayout, bridgePlayback]);

    // Re-measure on fullscreen changes even if no viewport resize fires.
    useEffect(() => {
        if (active) syncVideoLayout();
    }, [active, fullscreen, syncVideoLayout]);

    const formatTime = (value) => {
        if (!Number.isFinite(value) || value < 0) return "0:00";
        const hours = Math.floor(value / 3600);
        const minutes = Math.floor((value % 3600) / 60);
        const seconds = Math.floor(value % 60).toString().padStart(2, "0");
        return hours > 0 ? hours + ":" + minutes.toString().padStart(2, "0") + ":" + seconds : minutes + ":" + seconds;
    };

    const updateBuffered = useCallback(() => {
        const video = videoRef.current;
        if (bridgePlayback) return;
        if (!video || !Number.isFinite(video.duration) || video.duration <= 0) { setBufferedPercent(0); return; }
        let end = 0;
        for (let index = 0; index < video.buffered.length; index += 1) end = Math.max(end, video.buffered.end(index));
        setBufferedPercent(Math.max(0, Math.min(100, (end / video.duration) * 100)));
    }, [bridgePlayback]);

    const showCenterFeedback = useCallback((kind, label = "") => {
        setCenterFeedback({kind, label, sequence: ++centerFeedbackSequenceRef.current});
        window.clearTimeout(feedbackTimerRef.current);
        feedbackTimerRef.current = window.setTimeout(() => setCenterFeedback(null), 1050);
    }, []);

    const showSeekFeedback = useCallback((seconds) => {
        setSeekFeedback({side: seconds > 0 ? "right" : "left", label: (seconds > 0 ? "+" : "") + seconds + "s"});
        window.clearTimeout(seekTimerRef.current);
        seekTimerRef.current = window.setTimeout(() => setSeekFeedback(null), 820);
    }, []);

    const revealControls = useCallback(() => {
        setHiddenPausedSource(null);
        setControlsVisible(true);
        window.clearTimeout(controlsTimerRef.current);
        const currentlyPlaying = bridgePlayback ? playing : Boolean(videoRef.current && !videoRef.current.paused);
        if (currentlyPlaying && !showShortcuts) {
            controlsTimerRef.current = window.setTimeout(() => {
                const stillPlaying = bridgePlayback ? playing : Boolean(videoRef.current && !videoRef.current.paused);
                if (stillPlaying && !showShortcuts) setControlsVisible(false);
            }, 3000);
        }
    }, [bridgePlayback, playing, showShortcuts]);

    const toggleSurfaceControls = useCallback(() => {
        const paused = bridgePlayback ? !playing : Boolean(videoRef.current?.paused);
        if (!paused || playbackError || showShortcuts || trackMenuType) {
            revealControls();
            return;
        }
        window.clearTimeout(controlsTimerRef.current);
        setControlsVisible(true);
        setHiddenPausedSource((source) => source === streamUrl ? null : streamUrl);
    }, [bridgePlayback, playbackError, playing, revealControls, showShortcuts, streamUrl, trackMenuType]);

    const audioContextRef = useRef(null);
    const audioSourceRef = useRef(null);
    const audioSplitterRef = useRef(null);
    const audioMergerRef = useRef(null);
    const audioDownmixRef = useRef(null);
    const audioChannelGainsRef = useRef([]);
    const audioRoutingChannelsRef = useRef(null);
    const audioCompressorRef = useRef(null);
    const audioGainRef = useRef(null);

    // MKV track inventory runs asynchronously. A Colab tunnel may be slow enough
    // that playback starts before the channel count is known. Keep the single
    // MediaElementAudioSourceNode alive, but allow its downstream routing to be
    // rebuilt as soon as Matroska metadata reveals the actual channel layout.
    const configureBrowserAudioRouting = useCallback((sourceChannels = 0) => {
        const context = audioContextRef.current;
        const source = audioSourceRef.current;
        const compressor = audioCompressorRef.current;
        if (!context || !source || !compressor) return false;

        // Do not rely on the asynchronous Matroska header scan to discover the
        // channel count. That scan can fail or finish late through hosted tunnels.
        // A ChannelSplitterNode exposes eight discrete outputs; outputs beyond
        // the media's actual channel count are silent, so stereo remains stereo
        // while 5.1/7.1 dialogue is available on its own center channel.
        const ROUTED_CHANNEL_COUNT = 8;
        if (audioRoutingChannelsRef.current === ROUTED_CHANNEL_COUNT) return true;

        try {
            source.disconnect();
            audioSplitterRef.current?.disconnect();
            audioMergerRef.current?.disconnect();
            audioDownmixRef.current?.disconnect();
            audioChannelGainsRef.current.forEach((node) => node.disconnect());

            const splitter = context.createChannelSplitter(ROUTED_CHANNEL_COUNT);
            const merger = context.createChannelMerger(2);
            merger.channelInterpretation = "discrete";
            const channelGains = [];

            const route = (channel, output, level) => {
                const channelGain = context.createGain();
                channelGain.gain.value = level;
                splitter.connect(channelGain, channel, 0);
                channelGain.connect(merger, 0, output);
                channelGains.push(channelGain);
            };

            // Matroska's common 5.1/7.1 channel order:
            // L, R, C, LFE, surround/back L, surround/back R,
            // additional surround L, additional surround R.
            // The 8-output splitter also works when metadata is unavailable:
            // absent source channels simply produce silent splitter outputs.
            if (Number(sourceChannels) === 1) {
                route(0, 0, 0.707);
                route(0, 1, 0.707);
            } else {
                route(0, 0, 1);
                route(1, 1, 1);
                route(2, 0, 1.4);
                route(2, 1, 1.4);
                route(3, 0, 0.25);
                route(3, 1, 0.25);
                route(4, 0, 0.65);
                route(5, 1, 0.65);
                route(6, 0, 0.5);
                route(7, 1, 0.5);
            }

            source.connect(splitter);
            merger.connect(compressor);

            audioSplitterRef.current = splitter;
            audioMergerRef.current = merger;
            audioDownmixRef.current = null;
            audioChannelGainsRef.current = channelGains;
            audioRoutingChannelsRef.current = ROUTED_CHANNEL_COUNT;

            console.info("StoreLimitless browser audio routing configured", {
                detectedSourceChannels: Number(sourceChannels) || "unknown",
                routedChannels: ROUTED_CHANNEL_COUNT,
                downmix: "explicit channel-by-channel surround-to-stereo matrix",
                dialogueChannelBoost: "channel 2 (center) lifted to 1.4x into both stereo outputs",
                metadataRequired: false,
            });
            return true;
        } catch (error) {
            console.warn("StoreLimitless could not configure browser audio channel routing:", error);
            return false;
        }
    }, []);

    const ensureBrowserAudioGraph = useCallback((sourceChannels = 0) => {
        const video = videoRef.current;
        if (!video) return false;

        if (audioGainRef.current && audioCompressorRef.current && audioContextRef.current) {
            if (sourceChannels > 0) {
                configureBrowserAudioRouting(sourceChannels);
            }
            return true;
        }

        const AudioContextConstructor = window.AudioContext || window.webkitAudioContext;
        if (!AudioContextConstructor) return false;

        let context = null;
        let source = null;
        let compressor = null;
        let gain = null;

        try {
            context = new AudioContextConstructor();
            source = context.createMediaElementSource(video);

            compressor = context.createDynamicsCompressor();
            compressor.channelCount = 2;
            compressor.channelCountMode = "explicit";
            compressor.channelInterpretation = "speakers";
            compressor.threshold.value = -30;
            compressor.knee.value = 18;
            compressor.ratio.value = 6;
            compressor.attack.value = 0.003;
            compressor.release.value = 0.3;

            gain = context.createGain();
            gain.channelCount = 2;
            gain.channelCountMode = "explicit";
            gain.channelInterpretation = "speakers";
            gain.gain.value = 1;
            compressor.connect(gain);

            // The player is intended for laptop/headphone stereo playback.
            try {
                const destination = context.destination;
                destination.channelCount = 2;
                destination.channelCountMode = "explicit";
                destination.channelInterpretation = "speakers";
            } catch (error) {
                console.warn("StoreLimitless could not force a stereo browser audio output:", error);
            }
            gain.connect(context.destination);

            audioContextRef.current = context;
            audioSourceRef.current = source;
            audioRoutingChannelsRef.current = null;
            audioCompressorRef.current = compressor;
            audioGainRef.current = gain;

            if (!configureBrowserAudioRouting(sourceChannels)) {
                throw new Error("Could not establish a browser audio channel route.");
            }

            // Web Audio now owns volume scaling. Keep the media element at unity.
            video.volume = 1;
            video.muted = false;
            console.info("StoreLimitless browser audio graph initialized", {
                detectedSourceChannels: sourceChannels || "unknown",
                routingCanUpgradeAfterInventory: true,
                resumeDeferredUntilUserGesture: true,
            });
            return true;
        } catch (error) {
            console.warn("StoreLimitless could not initialize browser audio processing:", error);
            source?.disconnect();
            audioSplitterRef.current?.disconnect();
            audioMergerRef.current?.disconnect();
            audioDownmixRef.current?.disconnect();
            audioChannelGainsRef.current.forEach((node) => node.disconnect());
            compressor?.disconnect();
            gain?.disconnect();
            if (context) void context.close().catch(() => {});
            audioContextRef.current = null;
            audioSourceRef.current = null;
            audioSplitterRef.current = null;
            audioMergerRef.current = null;
            audioDownmixRef.current = null;
            audioChannelGainsRef.current = [];
            audioRoutingChannelsRef.current = null;
            audioCompressorRef.current = null;
            audioGainRef.current = null;
            return false;
        }
    }, [configureBrowserAudioRouting]);

    // Upgrade an already-running fallback downmix when the asynchronous
    // Matroska header scan finishes after playback has begun.
    useEffect(() => {
        if (!bridgePlayback && browserAudioChannelCount > 0) {
            if (audioContextRef.current && audioGainRef.current) {
                configureBrowserAudioRouting(browserAudioChannelCount);
            }
        }
    }, [browserAudioChannelCount, configureBrowserAudioRouting, bridgePlayback]);

    const togglePlayback = useCallback(() => {
        const video = videoRef.current;
        if (bridgePlayback) {
            if (useMovi && !moviTransportRef.current?.isReady()) return;
            setPlaybackError("");
            if (nativeStateRef.current?.playWhenReady ?? playing) {
                playbackBridge.pauseNativeVideo?.();
                showCenterFeedback("pause");
            } else {
                setBuffering(true);
                playbackBridge.playNativeVideo?.();
                showCenterFeedback("play");
            }
            revealControls();
            return;
        }
        if (!video) return;
        if (video.paused || video.ended) {
            setPlaybackError("");
            setBuffering(true);
            if (ensureBrowserAudioGraph(browserAudioChannelCount)) {
                const context = audioContextRef.current;
                const gain = audioGainRef.current;
                video.volume = 1;
                video.muted = false;
                if (context && gain) {
                    gain.gain.setTargetAtTime(muted ? 0 : volumeRef.current, context.currentTime, 0.015);
                    if (context.state === "suspended") {
                        void context.resume().catch((error) => {
                            console.warn("StoreLimitless could not resume browser audio:", error);
                        });
                    }
                }
            } else {
                // Keep native HTML media audio as a safe fallback if Web Audio
                // is unavailable on this browser.
                video.volume = Math.min(1, volumeRef.current);
                video.muted = muted;
            }
            armBufferWatchdog();
            void video.play()
                .then(() => showCenterFeedback("play"))
                .catch((error) => {
                    clearBufferWatchdog();
                    setBuffering(false);
                    setPlaybackError(
                        error?.name === "NotAllowedError"
                            ? "The browser blocked playback. Tap Retry to start the video again."
                            : `Playback could not start: ${error?.message || error?.name || "unknown media error"}`
                    );
                });
        } else {
            video.pause();
            showCenterFeedback("pause");
        }
        revealControls();
    }, [armBufferWatchdog, browserAudioChannelCount, clearBufferWatchdog, ensureBrowserAudioGraph, bridgePlayback, muted, playbackBridge, playing, useMovi, revealControls, showCenterFeedback, volumeRef]);

    // Keep hidden persistent viewers silent while the dashboard view is active.
    useEffect(() => {
        if (!active) {
            if (bridgePlayback) {
                playbackBridge.pauseNativeVideo?.();
                if (isNativeMedia3) nativeBridge.setNativeVideoBounds?.(0, 0, 0, 0);
            } else {
                videoRef.current?.pause();
            }
            setControlsVisible(true);
        }
    }, [active, bridgePlayback, playbackBridge, isNativeMedia3, nativeBridge]);

    const seekTo = useCallback((time) => {
        if (bridgePlayback) {
            if (!Number.isFinite(duration) || duration <= 0) return false;
            const next = Math.max(0, Math.min(duration, time));
            playbackBridge.seekNativeVideo?.(next);
            setCurrentTime(next);
            return true;
        }
        const video = videoRef.current;
        if (!video || !Number.isFinite(video.duration)) return false;
        video.currentTime = Math.max(0, Math.min(video.duration, time));
        setCurrentTime(video.currentTime);
        updateBuffered();
        return true;
    }, [duration, bridgePlayback, playbackBridge, updateBuffered]);

    const resumeAppliedRef = useRef(false);
    const lastQueuedPositionRef = useRef(null);
    const playbackWasStartedRef = useRef(false);
    const activityTokenRef = useRef(getToken());
    const endedRef = useRef(false);
    if (playing) {
        playbackWasStartedRef.current = true;
        endedRef.current = false;
    }

    useEffect(() => {
        if (!active || resumeAppliedRef.current || !activityFileId || !Number.isFinite(duration) || duration <= 0) return;
        if (Number.isFinite(resumeAt) && resumeAt > 0 && resumeAt < duration) {
            // A new Android bridge starts at the saved position before prepare.
            // Older APKs and browsers seek once the real duration is available.
            if (!useMovi && !(isNativeMedia3 && typeof nativeBridge.openNativeVideoAt === "function")) {
                try { if (!seekTo(resumeAt)) return; } catch { return; }
            }
        }
        resumeAppliedRef.current = true;
    }, [active, activityFileId, duration, isNativeMedia3, nativeBridge, resumeAt, seekTo, useMovi]);

    const savePlayback = useCallback((finished = false, exact = false) => {
        if (finished) endedRef.current = true;
        if (!activityFileId || !resumeAppliedRef.current || !playbackWasStartedRef.current || activityTokenRef.current !== getToken()) return;
        const snapshot = playbackSnapshotRef.current;
        if (!snapshot) return;
        const length = Number(snapshot.duration);
        const position = endedRef.current ? 0 : Math.min(Number(snapshot.currentTime), length);
        if (!Number.isFinite(position) || !Number.isFinite(length) || length <= 0 || position < 0) return;
        if (lastQueuedPositionRef.current !== null &&
            (exact ? lastQueuedPositionRef.current === position : Math.abs(lastQueuedPositionRef.current - position) < 0.5)) return;
        lastQueuedPositionRef.current = position;
        void queuePlaybackCheckpoint(activityFileId, {position_seconds: position, duration_seconds: length}, activityTokenRef.current)
            .catch(() => {
                if (lastQueuedPositionRef.current === position) lastQueuedPositionRef.current = null;
            });
    }, [activityFileId]);

    nativeCheckpointRef.current = (finished) => savePlayback(finished, true);

    useEffect(() => {
        if (!activityFileId || !active) return undefined;
        const captureBrowser = () => {
            const video = videoRef.current;
            if (!bridgePlayback && video && Number.isFinite(video.duration) && video.duration > 0 && Number.isFinite(video.currentTime)) {
                playbackSnapshotRef.current = {currentTime: video.currentTime, duration: video.duration};
            }
        };
        const checkpoint = (exact = false) => { captureBrowser(); savePlayback(false, exact); };
        const timer = window.setInterval(() => checkpoint(), 15000);
        const onHidden = () => { if (document.visibilityState === "hidden") checkpoint(true); };
        const onPageHide = () => checkpoint(true);
        document.addEventListener("visibilitychange", onHidden);
        window.addEventListener("pagehide", onPageHide);
        return () => {
            window.clearInterval(timer);
            document.removeEventListener("visibilitychange", onHidden);
            window.removeEventListener("pagehide", onPageHide);
            // Native cleanup may already have released Media3. Use its last
            // delivered timeline sample (250 ms), not a reset player position.
            savePlayback(false, true);
        };
    }, [activityFileId, active, bridgePlayback, savePlayback]);

    const applyMoviSettings = useEffectEvent((transport) => {
        transport.setNativeVideoVolume(volumeRef.current, muted);
        transport.setNativeVideoPlaybackRate(playbackRate);
    });
    useEffect(() => {
        if (!useMovi || !active || !moviCanvasRef.current) return undefined;
        let cancelled = false, failed = false, player = null, transport = null, observer = null, interval = null;
        let lastProgress = Date.now(), previousTime = -1, lastPlaying = false, trackKey = "";
        const canvas = moviCanvasRef.current;
        const fallback = () => {
            if (cancelled || failed) return;
            failed = true;
            restorePlaybackRef.current = {time: playbackSnapshotRef.current?.currentTime ?? resumeAt, playing: Boolean(transport?.isPlaying())};
            savePlayback(false, true);
            transport?.close();
            setBuffering(false); setPlaying(false); setPlaybackError("");
            setMoviFailedFor(streamUrl);
        };
        const timeout = window.setTimeout(fallback, 45000);
        setBuffering(true);
        setNativeTracks({audio: [], video: [], text: []}); setTextTracks([]); setCaptionsOn(false);
        const publish = (selected, intendedPlaying) => {
            if (cancelled || failed || !player) return;
            const state = player.getState();
            if (state === "error") { fallback(); return; }
            const length = Number(player.getDuration()), position = Number(player.getCurrentTime());
            const nowPlaying = intendedPlaying && state !== "ended";
            if (Number.isFinite(length) && length > 0 && Number.isFinite(position)) {
                const time = Math.max(0, Math.min(position, length));
                playbackSnapshotRef.current = {currentTime:time, duration:length};
                setDuration(length); setCurrentTime(time);
                setBufferedPercent(Math.max(0, Math.min(100, 100 * Number(player.getBufferedTime() || time) / length)));
                if (Math.abs(time - previousTime) > 0.05 || !nowPlaying) lastProgress = Date.now();
                previousTime = time;
                if (nowPlaying && Date.now() - lastProgress > 45000) { fallback(); return; }
            }
            nativeStateRef.current = {playWhenReady:intendedPlaying};
            if (nowPlaying) { playbackWasStartedRef.current = true; endedRef.current = false; }
            setPlaying(nowPlaying);
            setBuffering(state === "buffering" || state === "seeking" || state === "loading");
            if (lastPlaying && !nowPlaying) savePlayback(state === "ended", true);
            lastPlaying = nowPlaying;
            const groups = moviTrackGroups(player, selected), key = JSON.stringify(groups);
            if (key !== trackKey) {
                trackKey = key; setNativeTracks(groups); setTextTracks(groups.text);
                setCaptionsOn(groups.text.some(track => track.selected));
            }
        };
        void (async () => {
            try {
                const MoviPlayer = await loadMovi();
                if (cancelled || failed) return;
                player = new MoviPlayer({source:{type:"url", url:streamUrl}, canvas, renderer:"canvas", decoder:"auto", cache:{type:"lru", maxSizeMB:32}});
                moviPlayerRef.current = player;
                transport = createMoviTransport(player, fallback, publish);
                moviTransportRef.current = transport;
                player.on("error", fallback);
                player.on("ended", () => {
                    if (cancelled || failed) return;
                    transport.ended(); savePlayback(true, true); setControlsVisible(true);
                });
                await player.load();
                if (cancelled || failed) return;
                const videos = player.getVideoTracks();
                if (videos.length !== 1) { fallback(); return; }
                const track = videos[0];
                if (track.width > 0 && track.height > 0) setVideoAspect(track.width / track.height);
                player.setSubtitleOverlay(moviSubtitleRef.current);
                const resize = () => {
                    if (cancelled || failed) return;
                    const ratio = Math.min(2, window.devicePixelRatio || 1);
                    player.resizeCanvas(Math.max(1, Math.round(canvas.clientWidth * ratio)), Math.max(1, Math.round(canvas.clientHeight * ratio)));
                };
                if (typeof ResizeObserver !== "undefined") { observer = new ResizeObserver(resize); observer.observe(canvas); }
                resize();
                applyMoviSettings(transport);
                player.setSubtitleControlsPadding(controlsRef.current?.offsetHeight || 0);
                const length = Number(player.getDuration());
                if (resumeAt > 0 && resumeAt < length) await player.seek(resumeAt);
                if (cancelled || failed) return;
                resumeAppliedRef.current = true;
                transport.setReady({audio:player.getAudioTracks()[0]?.id, video:track.id, text:null});
                window.clearTimeout(timeout); setBuffering(false);
                interval = window.setInterval(() => transport.refresh(), 250);
            } catch { fallback(); }
        })();
        return () => {
            cancelled = true;
            window.clearTimeout(timeout); window.clearInterval(interval); observer?.disconnect();
            if (transport?.isReady()) savePlayback(false, true);
            transport?.close();
            if (moviTransportRef.current === transport) moviTransportRef.current = null;
            if (moviPlayerRef.current === player) moviPlayerRef.current = null;
            nativeStateRef.current = null;
            try { Promise.resolve(player?.destroy()).catch(() => {}); } catch { /* Release on fallback. */ }
        };
    }, [useMovi, active, streamUrl, resumeAt, setVideoAspect, savePlayback]);
    useEffect(() => {
        if (useMovi) moviPlayerRef.current?.setSubtitleControlsPadding(controlsVisible ? controlsRef.current?.offsetHeight || 0 : 0);
    }, [useMovi, controlsVisible, captionScale]);

    const seekBy = useCallback((seconds, feedback = true) => {
        if (bridgePlayback) {
            if (!Number.isFinite(duration) || duration <= 0) return;
            const next = Math.max(0, Math.min(duration, currentTime + seconds));
            playbackBridge.seekNativeVideo?.(next);
            setCurrentTime(next);
            if (feedback) showSeekFeedback(seconds);
            return;
        }
        const video = videoRef.current;
        if (!video || !Number.isFinite(video.duration)) return;
        const next = Math.max(0, Math.min(video.duration, video.currentTime + seconds));
        video.currentTime = next;
        setCurrentTime(next);
        if (feedback) showSeekFeedback(seconds);
    }, [currentTime, duration, bridgePlayback, playbackBridge, showSeekFeedback]);

    const applyBrowserVolume = useCallback((
        nextVolume,
        nextMuted,
        {allowCreate = false, allowResume = false} = {},
    ) => {
        const video = videoRef.current;
        if (!video) return false;

        if (nextVolume > 1 || audioGainRef.current) {
            if (!audioGainRef.current) {
                if (!allowCreate || !ensureBrowserAudioGraph(browserAudioChannelCount)) {
                    // Metadata events are not user gestures. Keep native media
                    // audio available at its legal 0–100% range until the user
                    // starts playback or explicitly changes volume.
                    video.volume = Math.min(1, nextVolume);
                    video.muted = nextMuted;
                    return false;
                }
            }

            const context = audioContextRef.current;
            const gain = audioGainRef.current;
            if (!context || !gain) return false;

            video.volume = 1;
            video.muted = false;
            gain.gain.setTargetAtTime(nextMuted ? 0 : nextVolume, context.currentTime, 0.015);
            if (allowResume && context.state === "suspended") {
                void context.resume().catch((error) => {
                    console.warn("StoreLimitless could not resume browser audio after a user gesture:", error);
                });
            }
            return true;
        }

        video.volume = Math.min(1, nextVolume);
        video.muted = nextMuted;
        return true;
    }, [browserAudioChannelCount, ensureBrowserAudioGraph]);

    const changeVolume = useCallback((nextVolume, feedback = true) => {
        const next = Math.max(0, Math.min(2, Math.round(nextVolume * 100) / 100));
        volumeRef.current = next;
        setVolume(next);
        const nextMuted = next === 0;
        if (bridgePlayback) playbackBridge.setNativeVideoVolume?.(next, nextMuted);
        else {
            const applied = applyBrowserVolume(next, nextMuted, {allowCreate: true, allowResume: true});
            if (feedback && next > 1 && !applied) {
                showCenterFeedback("volume", "Audio boost unavailable");
                setMuted(nextMuted);
                return;
            }
        }
        setMuted(nextMuted);
        if (feedback) showCenterFeedback("volume", Math.round(next * 100) + "%");
    }, [applyBrowserVolume, bridgePlayback, playbackBridge, showCenterFeedback]);

    const handleVolumeWheel = useCallback((event) => {
        if (event.ctrlKey || event.metaKey || event.altKey) return;
        if (!Number.isFinite(event.deltaY) || event.deltaY === 0) return;
        if (event.target instanceof Element && event.target.closest(".ytp-modal")) return;

        // This listener is registered as non-passive so scrolling cannot be
        // randomly consumed by the browser instead of the player.
        event.preventDefault();

        const direction = event.deltaY < 0 ? 1 : -1;
        const magnitude = Math.abs(event.deltaY);
        let steps;

        if (event.deltaMode === WheelEvent.DOM_DELTA_LINE) {
            // A standard wheel notch reports roughly three lines.
            steps = Math.max(1, Math.round(magnitude / 3)) * direction;
            volumeWheelAccumulatorRef.current = 0;
        } else if (event.deltaMode === WheelEvent.DOM_DELTA_PAGE || magnitude >= 40) {
            // Normalize physical mouse-wheel notches to fixed 5% changes.
            steps = Math.max(1, Math.round(magnitude / 120)) * direction;
            volumeWheelAccumulatorRef.current = 0;
        } else {
            // Trackpads emit small pixel deltas; accumulate them into one notch.
            const signedPixels = -event.deltaY;
            const pending = volumeWheelAccumulatorRef.current;
            if (pending !== 0 && Math.sign(pending) !== Math.sign(signedPixels)) {
                volumeWheelAccumulatorRef.current = 0;
            }
            volumeWheelAccumulatorRef.current += signedPixels;
            steps = Math.trunc(volumeWheelAccumulatorRef.current / 100);
            volumeWheelAccumulatorRef.current -= steps * 100;
        }

        if (!steps) return;
        const current = volumeRef.current;
        const next = Math.max(0, Math.min(2, current + steps * 0.05));
        if (next === current) {
            volumeWheelAccumulatorRef.current = 0;
            return;
        }
        changeVolume(next);
    }, [changeVolume]);

    useEffect(() => {
        const player = wrapRef.current;
        if (!active || !player) return undefined;

        player.addEventListener("wheel", handleVolumeWheel, {passive: false});
        return () => {
            player.removeEventListener("wheel", handleVolumeWheel);
            volumeWheelAccumulatorRef.current = 0;
        };
    }, [active, handleVolumeWheel]);

    useEffect(() => {
        volumeRef.current = volume;
    }, [volume]);

    const toggleMute = useCallback(() => {
        const nextMuted = !muted;
        if (bridgePlayback) playbackBridge.setNativeVideoVolume?.(volume, nextMuted);
        else applyBrowserVolume(volume, nextMuted);
        setMuted(nextMuted);
        showCenterFeedback(nextMuted ? "muted" : "volume", nextMuted ? "Muted" : Math.round(volume * 100) + "%");
    }, [applyBrowserVolume, bridgePlayback, muted, playbackBridge, showCenterFeedback, volume]);

    const setPlayerFullscreen = useCallback(async (enabled, animated = false) => {
        const target = wrapRef.current;
        const stage = stageRef.current;
        const motion = motionRef.current;
        if (!target || !stage || !active || motion.busy) return;
        const mobile = animated || window.matchMedia("(any-pointer: coarse) and (max-width: 1024px)").matches;
        const current = isNativeMedia3 ? fullscreen : (document.fullscreenElement || document.webkitFullscreenElement) === target;
        if (current === enabled) { stopVideoMotion(); return; }
        const origin = motion.rect || readRect(stage);
        const viewport = viewportRect();
        if (enabled) {
            const rect = readRect(target);
            if (rect) motion.inline = {rect, viewportWidth:viewport.width, viewportHeight:viewport.height};
        }
        const changeFullscreen = async () => {
            if (isNativeMedia3) {
                setFullscreen(enabled);
                nativeBridge.setNativeVideoFullscreen?.(enabled);
                revealControls();
                return;
            }
            if (!enabled) {
                if (document.exitFullscreen) await document.exitFullscreen();
                else if (document.webkitExitFullscreen) await document.webkitExitFullscreen();
            } else {
                // Must be called synchronously in the user activation handler.
                if (target.requestFullscreen) await target.requestFullscreen();
                else if (target.webkitRequestFullscreen) await target.webkitRequestFullscreen();
                else throw new Error("Fullscreen unavailable");
                if (mobile) {
                    try { window.screen.orientation?.unlock?.(); } catch { /* browser policy */ }
                }
            }
        };
        const finish = () => stopVideoMotion();
        if (!mobile || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
            try { await changeFullscreen(); } catch { /* unsupported fullscreen */ }
            finally { finish(); }
            return;
        }
        motion.busy = true;
        const sequence = ++motion.sequence;
        if (!enabled) {
            // Shrink the actual playing surface before leaving the browser top
            // layer / restoring Android system bars. No cloned video element.
            animateVideoRect(origin, () => inlineVideoRect(motion.inline, viewportRect(), aspectRef.current), async () => {
                try { await changeFullscreen(); } catch { /* exit denied */ }
                finally {
                    // Browser fullscreenchange may have already cleared the
                    // animation. Native layout still needs its next paint.
                    if (!motion.busy) return;
                    const exitSequence = motion.sequence;
                    motion.frame = window.requestAnimationFrame(() => {
                        motion.frame = window.requestAnimationFrame(() => {
                            if (motion.sequence === exitSequence) finish();
                        });
                    });
                }
            });
        } else {
            if (origin) applyVideoRect(origin);
            try {
                await changeFullscreen();
                if (sequence !== motion.sequence) return;
                motion.frame = window.requestAnimationFrame(() => {
                    motion.frame = window.requestAnimationFrame(() => {
                        if (sequence !== motion.sequence) return;
                        animateVideoRect(motion.rect || origin, () => readRect(target) || viewportRect(), finish);
                    });
                });
            } catch { finish(); }
        }
    }, [active, animateVideoRect, applyVideoRect, fullscreen, isNativeMedia3, nativeBridge, revealControls, stopVideoMotion]);

    const toggleFullscreen = useCallback(() => setPlayerFullscreen(
        isNativeMedia3 ? !fullscreen : (document.fullscreenElement || document.webkitFullscreenElement) !== wrapRef.current
    ), [fullscreen, isNativeMedia3, setPlayerFullscreen]);

    const toggleCaptions = useCallback(() => {
        setTrackMenuType("text");
    }, []);

    const updateTrackState = useCallback(() => {
        if (browserShakaRef.current) return;

        // A Shaka 4032 fallback can destroy Shaka's player-track list before
        // the independent Matroska source inventory finishes. Once that source
        // inventory arrives, native HTMLMediaElement trackchange/metadata events
        // must not replace it with an empty (or incomplete) browser track list.
        const sourceFailure = browserMatroskaFailureRef.current;
        if (sourceFailure?.streamUrl === activeSource && Array.isArray(sourceFailure.tracks)) {
            const inventory = mapDetectedSourceTracks(sourceFailure.tracks);
            setBrowserTracks(inventory);
            setTextTracks(inventory.text);
            setCaptionsOn(inventory.text.some((track) => track.selected));
            return;
        }

        const tracks = readNativeVideoTracks(videoRef.current);
        setBrowserTracks(tracks);
        setTextTracks(tracks.text);
        setCaptionsOn(tracks.text.some((track) => track.selected));
    }, [activeSource]);

    const turnCaptionsOff = useCallback(() => {
        if (useMovi) {
            void moviTransportRef.current?.selectTrack("text", null).then(ok => { if (ok) setTrackMenuType(""); });
            return;
        }
        if (isNativeMedia3) {
            nativeBridge.selectNativeVideoTrack?.("text", -1, -1);
            setNativeCaptionLines([]);
            setNativeTracks((current) => ({
                ...current,
                text: current.text.map((track) => ({...track, selected: false})),
            }));
        } else if (browserShakaRef.current) {
            browserShakaRef.current.selectTextTrack(null);
            browserShakaRef.current.setTextTrackVisibility?.(false);
            setBrowserTracks((current) => ({
                ...current,
                text: current.text.map((track) => ({...track, selected: false})),
            }));
        } else {
            selectNativeVideoTrack(videoRef.current, "text", null);
            setBrowserTracks((current) => ({
                ...current,
                text: current.text.map((track) => ({...track, selected: false})),
            }));
        }
        setTextTracks((current) => current.map((track) => ({...track, selected: false})));
        setCaptionsOn(false);
        setTrackMenuType("");
    }, [isNativeMedia3, nativeBridge, useMovi]);

    const selectPlayerTrack = useCallback((kind, track) => {
        if (!track?.supported) return;
        if (useMovi) {
            void moviTransportRef.current?.selectTrack(kind, Number(track.trackIndex)).then(ok => { if (ok) setTrackMenuType(""); });
            return;
        }

        if (isNativeMedia3) {
            nativeBridge.selectNativeVideoTrack?.(kind, Number(track.groupIndex), Number(track.trackIndex));
            if (kind === "text") setNativeCaptionLines([]);
            setNativeTracks((current) => ({
                ...current,
                [kind]: current[kind].map((item) => ({...item, selected: item.id === track.id})),
            }));
        } else if (browserShakaRef.current && track.playerTrack) {
            const player = browserShakaRef.current;
            if (kind === "audio") player.selectAudioTrack(track.playerTrack, 3);
            else if (kind === "video") player.selectVideoTrack(track.playerTrack, true, 3);
            else {
                player.selectTextTrack(track.playerTrack);
                player.setTextTrackVisibility?.(true);
            }
            setBrowserTracks((current) => ({
                ...current,
                [kind]: current[kind].map((item) => ({...item, selected: item.id === track.id})),
            }));
        } else if (track.nativeTrack) {
            const selected = selectNativeVideoTrack(videoRef.current, kind, track.id);
            if (!selected) return;
            setBrowserTracks((current) => ({
                ...current,
                [kind]: current[kind].map((item) => ({...item, selected: item.id === track.id})),
            }));
        } else {
            return;
        }

        if (kind === "text") {
            setCaptionsOn(true);
            setNativeCaptionLines([]);
        }
        setTrackMenuType("");
    }, [isNativeMedia3, nativeBridge, useMovi]);

    const handleLoadedMetadata = useCallback((event) => {
        if (useMovi) return;
        const video = event.currentTarget;
        setPlaybackError("");
        setDuration(Number.isFinite(video.duration) ? video.duration : 0);
        setCurrentTime(video.currentTime || 0);
        applyBrowserVolume(volume, muted, {allowCreate: false, allowResume: false});
        video.playbackRate = playbackRate;
        updateBuffered();
        updateTrackState();
        const pending = restorePlaybackRef.current;
        if (pending) {
            try { video.currentTime = Math.min(pending.time, Number.isFinite(video.duration) ? video.duration : pending.time); } catch { /* Stream may not be seekable yet. */ }
            restorePlaybackRef.current = null;
            if (pending.playing) void video.play().catch(() => {});
        }
    }, [applyBrowserVolume, muted, playbackRate, updateBuffered, updateTrackState, volume, useMovi]);

    const handleVideoError = useCallback((event) => {
        // Shaka initialization can emit temporary media-element errors as
        // it attaches/detaches its MediaSource. Its own load result selects
        // the fallback and is the authoritative error during initialization.
        if (bridgePlayback || (useBrowserShaka && !browserShakaRef.current)) return;
        const video = event.currentTarget;
        const code = video.error?.code || 0;
        const failure = browserMatroskaFailureRef.current;
        const message = describeVideoError(code, {
            androidWebView: isAndroidWebView,
            matroska: matroskaSource,
            failure: failure?.streamUrl === activeSource ? failure : null,
        });
        const diagnostic = {
            code,
            message: video.error?.message || "",
            sourceType: matroskaSource ? "matroska" : "html-video",
            shakaErrorCode: failure?.code || null,
            readyState: video.readyState,
            networkState: video.networkState,
            userAgent: navigator.userAgent,
        };
        console.error("StoreLimitless video playback failed:", diagnostic);
        clearBufferWatchdog();
        setBuffering(false);
        setPlaying(false);
        setPlaybackError(message);
    }, [activeSource, clearBufferWatchdog, isAndroidWebView, bridgePlayback, matroskaSource, useBrowserShaka]);

    const retryPlayback = useCallback(() => {
        if (useMovi) {
            restorePlaybackRef.current = {time: playbackSnapshotRef.current?.currentTime ?? resumeAt, playing: true};
            setMoviFailedFor(streamUrl);
            setPlaybackError("");
            return;
        }
        if (isNativeMedia3) {
            setPlaybackError("");
            setBuffering(true);
            nativeBridge.retryNativeVideo?.();
            return;
        }
        if (matroskaSource && browserShakaFailedFor === streamUrl) {
            const video = videoRef.current;
            // Re-run the browser MKV engine after a failed CDN/manifest/network
            // load instead of permanently retrying an unsupported native src.
            restorePlaybackRef.current = {time: video?.currentTime || currentTime, playing: true};
            browserMatroskaFailureRef.current = null;
            setPlaybackError("");
            setBuffering(true);
            setBrowserShakaFailedFor("");
            return;
        }
        if (matroskaSource && browserShakaRef.current && browserShakaReloadRef.current) {
            const video = videoRef.current;
            const resumeAt = video?.currentTime || currentTime;
            setPlaybackError("");
            setBuffering(true);
            armBufferWatchdog();
            void browserShakaReloadRef.current(resumeAt)
                .then(() => video?.play())
                .catch((error) => {
                    clearBufferWatchdog();
                    setBuffering(false);
                    setPlaybackError("The MKV stream could not restart: " + (error?.message || error?.code || "unknown playback error"));
                    console.error("StoreLimitless could not reload the MKV stream:", error);
                });
            return;
        }
        const video = videoRef.current;
        if (!video) return;
        setPlaybackError("");
        setBuffering(true);
        armBufferWatchdog();
        restorePlaybackRef.current = {time: video.currentTime || currentTime, playing: true};
        try {
            video.load();
            void video.play().catch((error) => {
                clearBufferWatchdog();
                setBuffering(false);
                setPlaybackError(
                    error?.name === "NotAllowedError"
                        ? "The browser blocked playback. Tap Play to start the video."
                        : `Playback could not start: ${error?.message || error?.name || "unknown media error"}`
                );
            });
        } catch (error) {
            clearBufferWatchdog();
            setBuffering(false);
            setPlaybackError(`Playback could not restart: ${error?.message || "unknown media error"}`);
        }
    }, [armBufferWatchdog, browserShakaFailedFor, clearBufferWatchdog, currentTime, isNativeMedia3, matroskaSource, nativeBridge, streamUrl, useMovi, resumeAt]);

    useEffect(() => {
        if (!active || isNativeMedia3 || !matroskaSource || !streamUrl || !playbackError) return;
        const controller = new AbortController();
        void checkMatroskaStream(streamUrl, controller.signal).then(result => {
            if (!controller.signal.aborted) setStreamCheck({source: streamUrl, result});
        });
        return () => controller.abort();
    }, [active, isNativeMedia3, matroskaSource, playbackError, streamUrl]);

    const openWithAnotherPlayer = useCallback(() => {
        const bridge = window.AndroidTransfers;
        if (typeof bridge?.openVideoExternally !== "function" || !activeSource) return;
        bridge.openVideoExternally(activeSource);
    }, [activeSource]);

    const restoreLongPressSpeed = useCallback(() => {
        window.clearTimeout(longPressTimerRef.current);
        longPressTimerRef.current = null;

        const wasActive = longPressActiveRef.current;
        if (wasActive) {
            const video = videoRef.current;
            const originalRate = longPressOriginalRateRef.current;
            if (bridgePlayback && Number.isFinite(originalRate)) playbackBridge.setNativeVideoPlaybackRate?.(originalRate);
            else if (video && Number.isFinite(originalRate)) video.playbackRate = originalRate;
            longPressActiveRef.current = false;
            longPressOriginalRateRef.current = null;
            setHoldSpeedActive(false);
        }
        longPressPointerIdRef.current = null;
        return wasActive;
    }, [bridgePlayback, playbackBridge]);

    const handleSurfacePointerDown = useCallback((event) => {
        if (event.pointerType !== "touch" || motionRef.current.busy) return;
        if (!event.isPrimary) {
            surfaceTouchRef.current = null;
            stopVideoMotion();
            restoreLongPressSpeed();
            return;
        }
        if (event.target instanceof Element && (event.target.closest(".ytp-controls, .ytp-modal-backdrop, button, input, select, a") || !pictureRef.current?.contains(event.target))) return;
        const initial = readRect(stageRef.current);
        const full = isNativeMedia3 ? fullscreen : (document.fullscreenElement || document.webkitFullscreenElement) === wrapRef.current;
        const viewportHeight = viewportRect().height;
        surfaceTouchRef.current = {id: event.pointerId, x: event.clientX, y: event.clientY, time: event.timeStamp,
            moved: false, initial, full, preview: false, held: false,
            viewportHeight, topEdge: full && fullscreenTopEdge(event.clientY, viewportHeight)};
        // Capture only a touch that starts on the video surface, never controls.
        try { event.currentTarget.setPointerCapture?.(event.pointerId); } catch { /* optional */ }

        window.clearTimeout(longPressTimerRef.current);
        longPressActiveRef.current = false;
        longPressOriginalRateRef.current = null;
        longPressPointerIdRef.current = event.pointerId;

        longPressTimerRef.current = window.setTimeout(() => {
            if (bridgePlayback && !playing) {
                longPressPointerIdRef.current = null;
                longPressTimerRef.current = null;
                return;
            }
            const video = videoRef.current;
            if (!bridgePlayback && (!video || video.paused || video.ended)) {
                longPressPointerIdRef.current = null;
                longPressTimerRef.current = null;
                return;
            }

            longPressOriginalRateRef.current = bridgePlayback ? playbackRate : video.playbackRate;
            longPressActiveRef.current = true;
            if (bridgePlayback) playbackBridge.setNativeVideoPlaybackRate?.(2);
            else video.playbackRate = 2;
            setHoldSpeedActive(true);
            revealControls();
            longPressTimerRef.current = null;
        }, 500);
    }, [fullscreen, isNativeMedia3, bridgePlayback, playbackBridge, playbackRate, playing, revealControls, restoreLongPressSpeed, stopVideoMotion]);

    // A release outside the video surface must still cancel the temporary speed.
    useEffect(() => {
        const handleGlobalPointerEnd = (event) => {
            if (event.pointerId !== longPressPointerIdRef.current) return;
            restoreLongPressSpeed();
        };
        window.addEventListener("pointerup", handleGlobalPointerEnd);
        window.addEventListener("pointercancel", handleGlobalPointerEnd);
        return () => {
            window.removeEventListener("pointerup", handleGlobalPointerEnd);
            window.removeEventListener("pointercancel", handleGlobalPointerEnd);
        };
    }, [restoreLongPressSpeed]);

    const handleSurfacePointerMove = useCallback((event) => {
        const start = surfaceTouchRef.current;
        if (!start || event.pointerId !== start.id) return;
        const dx = event.clientX - start.x, dy = event.clientY - start.y;
        if (!start.moved && Math.hypot(dx, dy) > 12) {
            start.moved = true;
            start.held = restoreLongPressSpeed();
        }
        if (!start.initial || start.held || motionRef.current.busy ||
            window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
        const viewport = viewportRect();
        const previewDistance = start.full ? fullscreenPreviewDistance(start.viewportHeight, start.topEdge) : 12;
        if (!start.preview && (Math.abs(dy) < previewDistance || Math.abs(dy) < Math.abs(dx) * 1.5 ||
            (start.full ? dy <= 0 : dy >= 0))) return;
        start.preview = true;
        const destination = start.full ? inlineVideoRect(motionRef.current.inline, viewport, aspectRef.current) : viewport;
        applyVideoRect(interpolateVideoRect(start.initial, destination, videoSwipeProgress(dy, start.full ? start.viewportHeight : viewport.height, start.full, start.topEdge)));
    }, [applyVideoRect, restoreLongPressSpeed]);

    const cancelSurfacePointer = useCallback(() => {
        const start = surfaceTouchRef.current;
        surfaceTouchRef.current = null;
        restoreLongPressSpeed();
        if (start?.preview && motionRef.current.rect && !motionRef.current.busy) {
            animateVideoRect(motionRef.current.rect, start.initial, stopVideoMotion);
        }
    }, [animateVideoRect, restoreLongPressSpeed, stopVideoMotion]);

    const handleSurfacePointerUp = useCallback((event) => {
        if (event.pointerType !== "touch" || !event.isPrimary) return;
        const start = surfaceTouchRef.current;
        surfaceTouchRef.current = null;
        const longPressed = restoreLongPressSpeed();
        if (!start || start.id !== event.pointerId) return;
        const video = videoRef.current;
        const surface = bridgePlayback ? pictureRef.current : video;
        if (!surface) { stopVideoMotion(); return; }
        const bounds = surface.getBoundingClientRect();
        if (!bounds.width) { stopVideoMotion(); return; }
        const x = (event.clientX - bounds.left) / bounds.width;
        const side = x < 1 / 3 ? "left" : x > 2 / 3 ? "right" : "center";
        const now = event.timeStamp;
        // Mobile browsers may synthesize a dblclick after the second touch.
        // Keep its timestamp so that event cannot trigger desktop fullscreen.
        lastTouchPointerAtRef.current = Date.now();
        ignoreNextClickRef.current = true;
        window.clearTimeout(ignoreClickTimerRef.current);
        ignoreClickTimerRef.current = window.setTimeout(() => { ignoreNextClickRef.current = false; }, 500);
        const dx = event.clientX - start.x;
        const dy = event.clientY - start.y;
        const isFullscreen = isNativeMedia3 ? fullscreen
            : (document.fullscreenElement || document.webkitFullscreenElement) === wrapRef.current;
        const viewportHeight = start.viewportHeight;
        // A slow drag may also exit, but must cross the same deliberate
        // distance as a fast swipe. Never commit a short system-bar peek.
        const slowCommit = (isFullscreen
            ? dy >= fullscreenExitDistance(viewportHeight, start.topEdge)
            : start.preview && dy < 0 && videoSwipeProgress(dy, viewportHeight, false) >= .5)
            && Math.abs(dy) > Math.abs(dx) * 1.5;
        const swipe = !longPressed && !start.held && start.full === isFullscreen
            ? (slowCommit ? !isFullscreen : fullscreenSwipe(dx, dy, now - start.time, isFullscreen, viewportHeight, start.topEdge)) : null;
        if (typeof swipe === "boolean" && !longPressed) {
            lastTouchTapRef.current = {side: "", time: 0};
            window.clearTimeout(clickTimerRef.current);
            clickTimerRef.current = null;
            void setPlayerFullscreen(swipe, true);
            return;
        }
        if (start.preview && motionRef.current.rect) animateVideoRect(motionRef.current.rect, start.initial, stopVideoMotion);
        if (longPressed || start.moved || Math.hypot(dx, dy) > 12) {
            lastTouchTapRef.current = {side: "", time: 0};
            if (longPressed) revealControls();
            return;
        }
        if (side === "center") {
            // A paused surface tap toggles chrome, not playback.
            toggleSurfaceControls();
            lastTouchTapRef.current = {side: "", time: 0};
            return;
        }
        const lastTap = lastTouchTapRef.current;
        if (lastTap.side === side && now - lastTap.time <= 320) {
            revealControls();
            seekBy(side === "right" ? 10 : -10);
            lastTouchTapRef.current = {side: "", time: 0};
        } else {
            toggleSurfaceControls();
            lastTouchTapRef.current = {side, time: now};
        }
    }, [animateVideoRect, fullscreen, isNativeMedia3, bridgePlayback, restoreLongPressSpeed, revealControls, seekBy, setPlayerFullscreen, stopVideoMotion, toggleSurfaceControls]);

    const handleVideoClick = useCallback((event) => {
        if (isNativeMedia3 && event.target instanceof Element && event.target.closest(".ytp-controls, .ytp-modal-backdrop, button")) return;
        // Clicking the video surface explicitly gives the player keyboard focus,
        // so left/right seek it until focus moves elsewhere.
        wrapRef.current?.focus({preventScroll: true});
        if (ignoreNextClickRef.current) {
            ignoreNextClickRef.current = false;
            window.clearTimeout(ignoreClickTimerRef.current);
            return;
        }
        if (event.detail > 1) {
            window.clearTimeout(clickTimerRef.current);
            clickTimerRef.current = null;
            return;
        }

        window.clearTimeout(clickTimerRef.current);
        clickTimerRef.current = null;
        toggleSurfaceControls();
    }, [isNativeMedia3, toggleSurfaceControls]);

    const handleVideoDoubleClick = useCallback((event) => {
        if (isNativeMedia3 && event.target instanceof Element && event.target.closest(".ytp-controls, .ytp-modal-backdrop, button")) return;
        window.clearTimeout(clickTimerRef.current);
        clickTimerRef.current = null;

        // Double-tap seeking is handled by handleSurfacePointerUp on touch.
        // Ignore the browser's follow-up dblclick so it does not also fullscreen.
        if (Date.now() - lastTouchPointerAtRef.current < 800) return;

        void toggleFullscreen();
    }, [isNativeMedia3, toggleFullscreen]);

    const setProgressFromPointer = useCallback((event) => {
        const bar = progressRef.current;
        if (!bar || !duration) return;
        const rect = bar.getBoundingClientRect();
        if (!rect.width) return;
        const fraction = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
        setHoverProgress({x: fraction * rect.width, time: fraction * duration, visible: true});
        if (draggingRef.current) seekTo(fraction * duration);
    }, [duration, seekTo]);

    const handleProgressDown = useCallback((event) => {
        if (event.button !== undefined && event.button !== 0) return;
        event.preventDefault();
        draggingRef.current = true;
        progressRef.current?.classList.add("ytp-dragging");
        try { progressRef.current?.setPointerCapture(event.pointerId); } catch { /* Older browsers may not support capture. */ }
        setProgressFromPointer(event);
        revealControls();
    }, [revealControls, setProgressFromPointer]);

    const handleProgressUp = useCallback((event) => {
        if (!draggingRef.current) return;
        setProgressFromPointer(event);
        draggingRef.current = false;
        progressRef.current?.classList.remove("ytp-dragging");
        try {
            if (progressRef.current?.hasPointerCapture(event.pointerId)) progressRef.current.releasePointerCapture(event.pointerId);
        } catch { /* Pointer capture may already have been released. */ }
    }, [setProgressFromPointer]);

    const finishSpacebarHold = useCallback((toggleQuickPress = false) => {
        if (!spaceKeyDownRef.current) return;

        spaceKeyDownRef.current = false;
        window.clearTimeout(spaceHoldTimerRef.current);
        spaceHoldTimerRef.current = null;

        if (spaceHoldActiveRef.current) {
            const video = videoRef.current;
            const originalRate = spaceHoldOriginalRateRef.current;
            if (bridgePlayback && Number.isFinite(originalRate)) playbackBridge.setNativeVideoPlaybackRate?.(originalRate);
            else if (video && Number.isFinite(originalRate)) video.playbackRate = originalRate;
            spaceHoldActiveRef.current = false;
            spaceHoldOriginalRateRef.current = null;
            setHoldSpeedActive(false);
        } else if (toggleQuickPress && active) {
            togglePlayback();
        }
    }, [active, bridgePlayback, playbackBridge, togglePlayback]);

    const handleKeyboardShortcut = useCallback((event) => {
        if (!active) return;
        const target = event.target;
        const tagName = target?.tagName?.toLowerCase();
        if (tagName === "input" || tagName === "textarea" || tagName === "select" || target?.isContentEditable) return;
        const targetInsidePlayer = target instanceof Element && Boolean(target.closest(".ytp-player"));
        const focusInsidePlayer = document.activeElement instanceof Element
            && Boolean(document.activeElement.closest(".ytp-player"));
        const key = event.key;
        const isArrowSeekKey = key === "ArrowLeft" || key === "ArrowRight";
        if (!targetInsidePlayer && !focusInsidePlayer && !isArrowSeekKey) return;
        if (showShortcuts && key !== "Escape") return;
        revealControls();
        const lower = key.toLowerCase();
        const video = videoRef.current;
        if (!video && !bridgePlayback) return;
        const liveDuration = bridgePlayback ? duration : video.duration;
        const livePaused = bridgePlayback ? !playing : video.paused;
        const liveVolume = bridgePlayback ? volume : video.volume;
        const liveMuted = bridgePlayback ? muted : video.muted;

        if (event.ctrlKey && !event.metaKey && !event.altKey) return;
        if (event.ctrlKey || event.metaKey || event.altKey) return;

        if (key === "Escape") {
            if (trackMenuType) { event.preventDefault(); setTrackMenuType(""); }
            else if (showShortcuts) { event.preventDefault(); setShowShortcuts(false); }
            else if (fullscreen || document.fullscreenElement) { event.preventDefault(); void toggleFullscreen(); }
            return;
        }
        if (event.shiftKey && (key === "?" || key === "/")) {
            event.preventDefault();
            setShowShortcuts(true);
            setControlsVisible(true);
            return;
        }
        if (event.shiftKey && (key === "<" || event.code === "Comma")) {
            event.preventDefault();
            const index = PLAYER_SPEED_OPTIONS.indexOf(playbackRate);
            const next = PLAYER_SPEED_OPTIONS[Math.max(0, index - 1)];
            setPlaybackRate(next);
            if (bridgePlayback) playbackBridge.setNativeVideoPlaybackRate?.(next);
            else video.playbackRate = next;
            showCenterFeedback("speed", next + "×");
            return;
        }
        if (event.shiftKey && (key === ">" || event.code === "Period")) {
            event.preventDefault();
            const index = PLAYER_SPEED_OPTIONS.indexOf(playbackRate);
            const next = PLAYER_SPEED_OPTIONS[Math.min(PLAYER_SPEED_OPTIONS.length - 1, index < 0 ? 0 : index + 1)];
            setPlaybackRate(next);
            if (bridgePlayback) playbackBridge.setNativeVideoPlaybackRate?.(next);
            else video.playbackRate = next;
            showCenterFeedback("speed", next + "×");
            return;
        }
        if (captionsOn && (key === "+" || (key === "=" && event.shiftKey))) {
            event.preventDefault();
            setCaptionScale(scale => Math.min(1.5, scale + 0.1));
            return;
        }
        if (captionsOn && key === "-") {
            event.preventDefault();
            setCaptionScale(scale => Math.max(0.75, scale - 0.1));
            return;
        }
        if ((key === " " || event.code === "Space") && target?.closest?.("button")) return;
        if (key === " " || event.code === "Space") {
            event.preventDefault();
            if (!spaceKeyDownRef.current) {
                spaceKeyDownRef.current = true;
                window.clearTimeout(spaceHoldTimerRef.current);
                spaceHoldTimerRef.current = window.setTimeout(() => {
                    const currentVideo = videoRef.current;
                    if (bridgePlayback ? !playing : !currentVideo || currentVideo.paused || currentVideo.ended) {
                        spaceHoldTimerRef.current = null;
                        return;
                    }

                    spaceHoldOriginalRateRef.current = bridgePlayback ? playbackRate : currentVideo.playbackRate;
                    spaceHoldActiveRef.current = true;
                    if (bridgePlayback) playbackBridge.setNativeVideoPlaybackRate?.(2);
                    else currentVideo.playbackRate = 2;
                    setHoldSpeedActive(true);
                    revealControls();
                    spaceHoldTimerRef.current = null;
                }, 500);
            }
            return;
        }
        if (lower === "k") { event.preventDefault(); togglePlayback(); return; }
        if (lower === "j") { event.preventDefault(); seekBy(-10); return; }
        if (lower === "l") { event.preventDefault(); seekBy(10); return; }
        if (key === "ArrowLeft") { event.preventDefault(); seekBy(-5); return; }
        if (key === "ArrowRight") { event.preventDefault(); seekBy(5); return; }
        if (key === "ArrowUp") { event.preventDefault(); changeVolume((liveMuted ? 0 : liveVolume) + 0.05); return; }
        if (key === "ArrowDown") { event.preventDefault(); changeVolume((liveMuted ? 0 : liveVolume) - 0.05); return; }
        if (lower === "m") { event.preventDefault(); toggleMute(); return; }
        if (lower === "f") { event.preventDefault(); void toggleFullscreen(); return; }
        if (lower === "c") {
            if (!textTracks.length) return;
            event.preventDefault();
            toggleCaptions();
            return;
        }
        let digit = /^[0-9]$/.test(key) ? key : "";
        if (!digit && /^Numpad[0-9]$/.test(event.code)) digit = event.code.slice(-1);
        if (digit) {
            event.preventDefault();
            if (Number.isFinite(liveDuration) && liveDuration > 0) seekTo((Number(digit) / 10) * liveDuration);
            return;
        }
        if (key === "Home") { event.preventDefault(); seekTo(0); return; }
        if (key === "End") { event.preventDefault(); seekTo(duration || liveDuration || 0); return; }
        if (key === "," && livePaused) { event.preventDefault(); seekBy(-1 / 30, false); return; }
        if (key === "." && livePaused) event.preventDefault(), seekBy(1 / 30, false);
    }, [
        active, captionsOn, changeVolume, duration, fullscreen, bridgePlayback, muted, trackMenuType,
        playbackBridge, playbackRate, playing, revealControls, seekBy, seekTo, showShortcuts, showCenterFeedback,
        textTracks.length, toggleCaptions, toggleFullscreen, toggleMute, togglePlayback, volume,
    ]);

    useEffect(() => {
        const handleSpacebarKeyUp = (event) => {
            if (event.code !== "Space" && event.key !== " ") return;
            if (!spaceKeyDownRef.current) return;
            event.preventDefault();
            finishSpacebarHold(true);
        };
        const handleWindowBlur = () => finishSpacebarHold(false);

        window.addEventListener("keyup", handleSpacebarKeyUp);
        window.addEventListener("blur", handleWindowBlur);
        return () => {
            window.removeEventListener("keyup", handleSpacebarKeyUp);
            window.removeEventListener("blur", handleWindowBlur);
            finishSpacebarHold(false);
        };
    }, [finishSpacebarHold]);

    useEffect(() => {
        window.addEventListener("keydown", handleKeyboardShortcut);
        return () => window.removeEventListener("keydown", handleKeyboardShortcut);
    }, [handleKeyboardShortcut]);

    useEffect(() => {
        const video = videoRef.current;
        const wrap = wrapRef.current;
        if (!video || !wrap) return;
        const picture = pictureRef.current;
        if (!picture) return;
        const managed = managedSubtitleCues.current;
        let layout;
        const position = track => {
            if (layout) positionDefaultCues(track, managed, layout.cueLine);
        };
        const measure = () => {
            // Lift captions above the visible overlay; reclaim the picture's
            // normal caption safe area when the controls fade out.
            const controlsHeight = controlsVisible && !pausedCleanView ? (controlsRef.current?.offsetHeight || 0) : 0;
            layout = subtitleLayout(picture.clientWidth, picture.clientHeight, aspectRef.current, 1, controlsHeight, captionScale);
            wrap.style.setProperty("--caption-size", layout.fontSize + "px");
            wrap.style.setProperty("--caption-bottom", layout.overlayBottom + "px");
            if (!isNativeMedia3) Array.from(video.textTracks || []).forEach(position);
        };
        const attached = new Map();
        const attach = track => {
            if (!track || attached.has(track)) return;
            const listener = () => position(track);
            track.addEventListener?.("cuechange", listener);
            attached.set(track, listener);
            position(track);
        };
        const syncTracks = () => {
            if (!isNativeMedia3) Array.from(video.textTracks || []).forEach(attach);
            measure();
        };
        const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null;
        observer?.observe(picture);
        if (controlsRef.current) observer?.observe(controlsRef.current);
        video.addEventListener("loadedmetadata", syncTracks);
        video.addEventListener("resize", measure);
        video.textTracks?.addEventListener?.("addtrack", syncTracks);
        video.textTracks?.addEventListener?.("change", syncTracks);
        window.addEventListener("resize", measure);
        syncTracks();
        return () => {
            observer?.disconnect();
            video.removeEventListener("loadedmetadata", syncTracks);
            video.removeEventListener("resize", measure);
            video.textTracks?.removeEventListener?.("addtrack", syncTracks);
            video.textTracks?.removeEventListener?.("change", syncTracks);
            window.removeEventListener("resize", measure);
            attached.forEach((listener, track) => track.removeEventListener?.("cuechange", listener));
        };
    }, [activeSource, captionScale, isNativeMedia3, useBrowserShaka, controlsVisible, pausedCleanView]);

    useEffect(() => {
        const video = videoRef.current;
        if (!video || bridgePlayback || useBrowserShaka) return undefined;
        const collections = [video.audioTracks, video.videoTracks, video.textTracks].filter(Boolean);
        collections.forEach((tracks) => {
            tracks.addEventListener?.("addtrack", updateTrackState);
            tracks.addEventListener?.("removetrack", updateTrackState);
            tracks.addEventListener?.("change", updateTrackState);
        });
        updateTrackState();
        return () => {
            collections.forEach((tracks) => {
                tracks.removeEventListener?.("addtrack", updateTrackState);
                tracks.removeEventListener?.("removetrack", updateTrackState);
                tracks.removeEventListener?.("change", updateTrackState);
            });
        };
    }, [activeSource, bridgePlayback, updateTrackState, useBrowserShaka]);


    useEffect(() => {
        try {
            window.localStorage.setItem("storelimitless-player-volume", String(volume));
            window.localStorage.setItem("storelimitless-player-muted", String(muted));
            window.localStorage.setItem("storelimitless-player-speed", String(playbackRate));
        } catch { /* Storage can be disabled by the browser. */ }
    }, [muted, playbackRate, volume]);

    useEffect(() => {
        if (isNativeMedia3) return;
        const handleFullscreenChange = () => {
            const full = (document.fullscreenElement || document.webkitFullscreenElement) === wrapRef.current;
            setFullscreen(full);
            if (!full) {
                surfaceTouchRef.current = null;
                stopVideoMotion();
            }
        };

        document.addEventListener("fullscreenchange", handleFullscreenChange);
        document.addEventListener("webkitfullscreenchange", handleFullscreenChange);
        return () => {
            document.removeEventListener("fullscreenchange", handleFullscreenChange);
            document.removeEventListener("webkitfullscreenchange", handleFullscreenChange);
        };
    }, [isNativeMedia3, stopVideoMotion]);

    useEffect(() => {
        if (playing && !showShortcuts) {
            window.clearTimeout(controlsTimerRef.current);
            controlsTimerRef.current = window.setTimeout(() => {
                const stillPlaying = bridgePlayback ? playing : Boolean(videoRef.current && !videoRef.current.paused);
                if (stillPlaying && !showShortcuts) setControlsVisible(false);
            }, 3000);
        } else {
            window.clearTimeout(controlsTimerRef.current);
            if (!playing) setControlsVisible(true);
        }
        return () => window.clearTimeout(controlsTimerRef.current);
    }, [bridgePlayback, playing, showShortcuts]);

    useEffect(() => {
        const videoElement = videoRef.current;
        return () => {
            window.clearTimeout(controlsTimerRef.current);
            window.clearTimeout(feedbackTimerRef.current);
            window.clearTimeout(seekTimerRef.current);
            window.clearTimeout(clickTimerRef.current);
            window.clearTimeout(ignoreClickTimerRef.current);
            window.clearTimeout(longPressTimerRef.current);
            window.clearTimeout(spaceHoldTimerRef.current);
            window.clearTimeout(bufferWatchdogRef.current);
            bufferWatchdogRef.current = null;
            if (spaceHoldActiveRef.current && Number.isFinite(spaceHoldOriginalRateRef.current)) {
                if (bridgePlayback) playbackBridge.setNativeVideoPlaybackRate?.(spaceHoldOriginalRateRef.current);
                else if (videoElement) videoElement.playbackRate = spaceHoldOriginalRateRef.current;
            }
            if (longPressActiveRef.current && Number.isFinite(longPressOriginalRateRef.current)) {
                if (bridgePlayback) playbackBridge.setNativeVideoPlaybackRate?.(longPressOriginalRateRef.current);
                else if (videoElement) videoElement.playbackRate = longPressOriginalRateRef.current;
            }
            spaceHoldActiveRef.current = false;
            spaceKeyDownRef.current = false;
            longPressActiveRef.current = false;
            audioGainRef.current?.disconnect();
            audioCompressorRef.current?.disconnect();
            audioChannelGainsRef.current.forEach((node) => node.disconnect());
            audioSplitterRef.current?.disconnect();
            audioMergerRef.current?.disconnect();
            audioDownmixRef.current?.disconnect();
            audioSourceRef.current?.disconnect();
            if (audioContextRef.current && audioContextRef.current.state !== "closed") {
                void audioContextRef.current.close().catch(() => {});
            }
            audioGainRef.current = null;
            audioCompressorRef.current = null;
            audioChannelGainsRef.current = [];
            audioSplitterRef.current = null;
            audioMergerRef.current = null;
            audioDownmixRef.current = null;
            audioRoutingChannelsRef.current = null;
            audioSourceRef.current = null;
            audioContextRef.current = null;
        };
    }, [bridgePlayback, playbackBridge]);



    const bufferedWidth = Math.max(0, Math.min(100, bufferedPercent));
    const playedWidth = duration > 0 ? Math.max(0, Math.min(100, (currentTime / duration) * 100)) : 0;
    const icon = (name, size = 24) => {
        const attrs = {width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": "true", focusable: "false"};
        let shape;
        switch (name) {
        case "play": shape = <path d="M8 5v14l11-7z" fill="currentColor" stroke="none" />; break;
        case "pause": shape = <><path d="M7 5h4v14H7z" fill="currentColor" stroke="none" /><path d="M15 5h4v14h-4z" fill="currentColor" stroke="none" /></>; break;
        case "volume": shape = <><path d="M11 5 6 9H3v6h3l5 4z" fill="currentColor" stroke="none" /><path d="M15.5 8.5a5 5 0 0 1 0 7M18 5.5a9 9 0 0 1 0 13" /></>; break;
        case "muted": shape = <><path d="M11 5 6 9H3v6h3l5 4z" fill="currentColor" stroke="none" /><path d="m16 9 5 6m0-6-5 6" /></>; break;
        case "fullscreen": shape = <path d="M8 4H4v4M16 4h4v4M4 16v4h4M20 16v4h-4" />; break;
        case "exitFullscreen": shape = <path d="M4 8h4V4M16 4v4h4M20 16h-4v4M8 20v-4H4" />; break;
        case "close": shape = <path d="m6 6 12 12M18 6 6 18" />; break;
        case "check": shape = <path d="m5 12 4 4L19 6" />; break;
        case "back": shape = <><path d="M10 5 3 12l7 7" /><path d="M3 12h12a6 6 0 0 1 6 6" /></>; break;
        case "forward": shape = <><path d="m14 5 7 7-7 7" /><path d="M21 12H9a6 6 0 0 0-6 6" /></>; break;
        case "speed": shape = <><path d="M12 3v3M4.9 4.9 7 7M3 12h3M5 19l2-2M19 19l-2-2M21 12h-3" /><path d="M12 12 17 8" /><circle cx="12" cy="12" r="9" /></>; break;
        default: shape = <circle cx="12" cy="12" r="8" />;
        }
        return <svg {...attrs}>{shape}</svg>;
    };

    return (
        <div
            ref={wrapRef}
            className={["ytp-player", isNativeMedia3 ? "ytp-native-media3" : "", isNativeMedia3 && fullscreen ? "ytp-native-fullscreen" : "", playing ? "ytp-playing" : "", controlsVisible && !pausedCleanView ? "" : "ytp-controls-hidden", pausedCleanView ? "ytp-paused-clean" : "", volumeExpanded ? "ytp-volume-expanded" : ""].join(" ")}
            tabIndex={0}
            role="region"
            aria-label="Video player"
            onMouseMove={() => { if (!pausedCleanView) revealControls(); }}
            onMouseEnter={() => { if (!pausedCleanView) revealControls(); }}
            onMouseLeave={() => {
                const stillPlaying = bridgePlayback ? playing : Boolean(videoRef.current && !videoRef.current.paused);
                if (stillPlaying) {
                    window.clearTimeout(controlsTimerRef.current);
                    controlsTimerRef.current = window.setTimeout(() => {
                        if (!showShortcuts) setControlsVisible(false);
                    }, 3000);
                }
                setHoverProgress((state) => ({...state, visible: false}));
            }}
            onPointerDown={bridgePlayback ? handleSurfacePointerDown : undefined}
            onPointerUp={bridgePlayback ? handleSurfacePointerUp : undefined}
            onPointerMove={bridgePlayback ? handleSurfacePointerMove : undefined}
            onPointerCancel={bridgePlayback ? cancelSurfacePointer : undefined}
            onClick={bridgePlayback ? handleVideoClick : undefined}
            onDoubleClick={bridgePlayback ? handleVideoDoubleClick : undefined}
            onTouchStart={() => { if (playing) revealControls(); }}
            onKeyDown={revealControls}
        >
            <style>{PLAYER_STYLES
                + ".ytp-paused-clean .ytp-center,.ytp-paused-clean .ytp-feedback,.ytp-paused-clean .ytp-seek,.ytp-paused-clean .ytp-controls{visibility:hidden;opacity:0;pointer-events:none}"
                + "@media(any-pointer:coarse){.ytp-video,.ytp-native-media3{touch-action:none;overscroll-behavior:contain}}"
                + ".ytp-stage{position:absolute;inset:0;overflow:hidden;border-radius:inherit;background:#000}.ytp-native-media3 .ytp-stage{background:transparent}.ytp-player[data-motion=true]{overflow:visible;background:transparent;z-index:40}.ytp-player[data-motion=true] .ytp-stage{z-index:40;touch-action:none}.ytp-player:fullscreen::backdrop{background:#000}"
                + ".ytp-player:not(.ytp-native-fullscreen){height:var(--sl-inline-height,auto)}.ytp-player:fullscreen{height:100dvh}.ytp-player:-webkit-full-screen{height:100dvh}.ytp-picture{position:absolute;inset:0;overflow:hidden;background:#000;border-radius:inherit}.ytp-native-media3 .ytp-picture{background:transparent}.ytp-picture{container-type:inline-size}.ytp-picture-controls{inset:auto 0 0;box-sizing:border-box;width:100%;max-height:100%;padding:clamp(10px,3cqw,32px) clamp(6px,1.5cqw,18px) clamp(3px,.8cqw,9px);background:linear-gradient(0deg,rgba(8,15,11,.88),rgba(8,15,11,.48) 58%,transparent);overflow:visible;overscroll-behavior:contain;text-shadow:0 1px 3px #000}.ytp-picture-controls .ytp-controls-row{flex-wrap:wrap;gap:clamp(2px,.7cqw,9px);row-gap:0}.ytp-picture-controls .ytp-button{width:clamp(28px,4.6cqw,46px);height:clamp(30px,4.5cqw,44px);border-radius:50%;flex-shrink:0}.ytp-picture-controls .ytp-button svg{width:clamp(17px,2.8cqw,26px);height:clamp(17px,2.8cqw,26px);filter:drop-shadow(0 1px 2px #0008)}.ytp-picture-controls .ytp-time{display:inline;font-size:clamp(10px,1.65cqw,14px);color:#fff;margin:0}.ytp-picture-controls .ytp-progress{height:16px;margin:0 2px 1px}.ytp-picture-controls .ytp-track{height:3px;border-radius:2px}.ytp-picture-controls .ytp-progress:hover .ytp-track,.ytp-picture-controls .ytp-progress:focus-visible .ytp-track,.ytp-picture-controls .ytp-progress.ytp-dragging .ytp-track{height:5px}.ytp-picture-controls .ytp-knob{width:11px;height:11px}.ytp-picture-controls .ytp-spacer{min-width:0}.ytp-picture-controls .ytp-volume-slider{width:0;max-width:0;opacity:0;accent-color:var(--accent)}.ytp-picture-controls .ytp-volume:hover .ytp-volume-slider,.ytp-picture-controls .ytp-volume:focus-within .ytp-volume-slider,.ytp-volume-expanded .ytp-picture-controls .ytp-volume-slider{width:clamp(32px,8cqw,68px);max-width:clamp(32px,8cqw,68px);opacity:1}.ytp-picture-controls .ytp-track-button{width:auto;min-width:30px;padding:0 4px;border-radius:5px;font-size:clamp(9px,1.4cqw,12px);letter-spacing:0}.ytp-picture-controls .ytp-track-button[aria-pressed=true]{color:var(--accent)}.ytp-picture-controls .ytp-track-button span{font-size:inherit!important}@container(max-width:260px){.ytp-picture-controls .ytp-time{flex:1 0 0;font-size:10px}.ytp-picture-controls .ytp-spacer{display:none}.ytp-picture-controls .ytp-button{width:26px;height:28px}.ytp-picture-controls .ytp-track-button{width:auto;min-width:24px;padding:0 2px}.ytp-picture-controls .ytp-controls-row{justify-content:space-between}}"
                + ".ytp-track-button{width:auto;min-width:34px;padding:0 4px;font-size:9px;font-weight:700;letter-spacing:.35px;}"
                + ".ytp-video::cue{font-size:var(--caption-size,18px);background-color:rgba(0,0,0,.55)!important;text-shadow:0 1px 2px #000;}"
                + (isNativeMedia3
                    ? ".ytp-player.ytp-native-media3{background:transparent}.ytp-player.ytp-native-media3 .ytp-video{opacity:0;pointer-events:none}.ytp-player.ytp-native-fullscreen{position:fixed;inset:0;z-index:999999;width:100vw;height:100dvh;max-width:none;max-height:none;aspect-ratio:auto;border-radius:0;margin:0}.ytp-native-caption{position:absolute;z-index:14;left:4%;right:4%;bottom:var(--caption-bottom,7%);text-align:center;pointer-events:none;white-space:pre-line;color:#fff;background:transparent;font-size:var(--caption-size,18px);line-height:1.35;padding:0;border:0;border-radius:0;-webkit-text-stroke:.35px rgba(0,0,0,.9);text-shadow:0 1px 2px rgba(0,0,0,.98),0 0 3px rgba(0,0,0,.9)}"
                    : "")}</style>
            <div ref={stageRef} className="ytp-stage">
            <div ref={pictureRef} className="ytp-picture">
            {useMovi && <><canvas ref={moviCanvasRef} className="ytp-video" style={{width:"100%",height:"100%",display:"block"}} aria-label={file?.name || "Video preview"}/><div ref={moviSubtitleRef} className="pointer-events-none absolute inset-0" style={{zIndex:12,fontSize:"var(--caption-size,18px)"}}/></>}
            <video
                ref={videoRef}
                style={useMovi ? {display:"none"} : undefined}
                className="ytp-video"
                crossOrigin="anonymous"
                src={bridgePlayback || useBrowserShaka ? undefined : activeSource}
                preload="metadata"
                playsInline
                controls={false}
                aria-label={file?.name || "Video preview"}
                onPointerDown={isNativeMedia3 ? undefined : handleSurfacePointerDown}
                onPointerUp={isNativeMedia3 ? undefined : handleSurfacePointerUp}
                onPointerMove={isNativeMedia3 ? undefined : handleSurfacePointerMove}
                onPointerCancel={isNativeMedia3 ? undefined : cancelSurfacePointer}
                onClick={isNativeMedia3 ? undefined : handleVideoClick}
                onDoubleClick={isNativeMedia3 ? undefined : handleVideoDoubleClick}
                onContextMenu={(event) => event.preventDefault()}
                onLoadedMetadata={handleLoadedMetadata}
                onError={handleVideoError}
                onEmptied={useMovi ? undefined : () => { clearBufferWatchdog(); setBuffering(false); setPlaybackError(""); }}
                onDurationChange={useMovi ? undefined : (event) => {
                    if (Number.isFinite(event.currentTarget.duration)) setDuration(event.currentTarget.duration);
                    updateBuffered();
                }}
                onTimeUpdate={useMovi ? undefined : (event) => {
                    const video = event.currentTarget;
                    const position = video.currentTime || 0;
                    if (Number.isFinite(video.duration) && video.duration > 0) playbackSnapshotRef.current = {currentTime: position, duration: video.duration};
                    setCurrentTime(position); updateBuffered();
                }}
                onSeeked={useMovi ? undefined : (event) => {
                    const video = event.currentTarget;
                    if (Number.isFinite(video.duration) && video.duration > 0) playbackSnapshotRef.current = {currentTime: video.currentTime, duration: video.duration};
                    if (video.paused) savePlayback(false, true);
                }}
                onProgress={updateBuffered}
                onPlay={useMovi ? undefined : () => { playbackWasStartedRef.current = true; endedRef.current = false; setPlaying(true); setBuffering(false); clearBufferWatchdog(); revealControls(); }}
                onPause={useMovi ? undefined : (event) => {
                    const video = event.currentTarget;
                    if (Number.isFinite(video.duration) && video.duration > 0) playbackSnapshotRef.current = {currentTime: video.currentTime, duration: video.duration};
                    savePlayback(video.ended, true);
                    setPlaying(false);
                    setBuffering(false);
                    clearBufferWatchdog();
                    setControlsVisible(true);
                    window.clearTimeout(controlsTimerRef.current);
                }}
                onWaiting={useMovi ? undefined : () => { setBuffering(true); armBufferWatchdog(); }}
                onStalled={useMovi ? undefined : () => { setBuffering(true); armBufferWatchdog(); }}
                onCanPlay={useMovi ? undefined : () => { setBuffering(false); clearBufferWatchdog(); }}
                onPlaying={useMovi ? undefined : () => { setBuffering(false); clearBufferWatchdog(); }}
                onEnded={useMovi ? undefined : (event) => {
                    const video = event.currentTarget;
                    if (Number.isFinite(video.duration) && video.duration > 0) playbackSnapshotRef.current = {currentTime: video.duration, duration: video.duration};
                    savePlayback(true, true);
                    setPlaying(false); setBuffering(false); clearBufferWatchdog(); setControlsVisible(true);
                }}
                onVolumeChange={useMovi ? undefined : (event) => {
                    if (!audioGainRef.current) {
                        volumeRef.current = event.currentTarget.volume;
                        setVolume(event.currentTarget.volume);
                        setMuted(event.currentTarget.muted);
                    }
                }}
                onRateChange={useMovi ? undefined : (event) => {
                    // The temporary 2× hold must not overwrite the user's saved speed.
                    if (!longPressActiveRef.current && !spaceHoldActiveRef.current) {
                        setPlaybackRate(event.currentTarget.playbackRate);
                    }
                }}
            />

            {isNativeMedia3 && nativeCaptionLines.length > 0 && <div className="ytp-native-caption" aria-live="off"><span style={{background:"rgba(0,0,0,.55)",padding:"2px 5px",boxDecorationBreak:"clone",WebkitBoxDecorationBreak:"clone"}}>{nativeCaptionLines.join("\n")}</span></div>}
            {buffering && !playbackError && <div className="ytp-spinner" role="status" aria-label="Buffering video" />}
            {playbackError && <div className="absolute inset-0 z-[18] flex flex-col items-center justify-center gap-3 bg-black/90 px-5 text-center">
                <span className="material-symbols-outlined text-[38px] text-[#ff767d]" aria-hidden="true">play_disabled</span>
                <p className="max-w-lg text-sm leading-6 text-white">{playbackError}</p>
                {!isNativeMedia3 && matroskaSource && <p role="status" className="max-w-lg text-xs leading-5 text-[#a0b3a7]">{streamCheck?.source === streamUrl ? streamCheck.result : "Checking the original MKV stream header…"}</p>}
                <div className="flex flex-wrap items-center justify-center gap-2">
                    <button type="button" onClick={retryPlayback} className="rounded-md border border-[#3ecf8e]/50 bg-[#17643d] px-4 py-2 text-xs font-semibold text-white hover:bg-[#1d794a]">Retry playback</button>
                    {typeof window.AndroidTransfers?.openVideoExternally === "function" && <button type="button" onClick={openWithAnotherPlayer} className="rounded-md border border-white/20 bg-white/10 px-4 py-2 text-xs font-semibold text-white hover:bg-white/15">Open with another player</button>}
                </div>
            </div>}
            {holdSpeedActive && <div className="pointer-events-none absolute left-1/2 top-4 z-[13] flex -translate-x-1/2 items-center gap-2 rounded-full border border-white/15 bg-black/75 px-4 py-2 text-sm font-semibold text-white shadow-lg backdrop-blur-sm" aria-live="polite">2× speed</div>}
            {centerFeedback && <div key={centerFeedback.sequence} className="ytp-feedback" aria-live="polite">{icon(centerFeedback.kind === "play" ? "play" : centerFeedback.kind === "pause" ? "pause" : centerFeedback.kind === "muted" ? "muted" : centerFeedback.kind === "speed" ? "speed" : "volume", 32)}{centerFeedback.label && <span>{centerFeedback.label}</span>}</div>}
            {seekFeedback && <div className={"ytp-seek " + seekFeedback.side} aria-live="polite">{icon(seekFeedback.side === "left" ? "back" : "forward", 28)}<span>{seekFeedback.label}</span></div>}

            <button type="button" className="ytp-center" inert={pausedCleanView} aria-label={playing ? "Pause video" : "Play video"} title={playing ? "Pause (K)" : "Play (K)"} onClick={(event) => { event.stopPropagation(); togglePlayback(); }}>
                {icon(playing ? "pause" : "play", 38)}
            </button>

            <div ref={controlsRef} className="ytp-controls ytp-picture-controls" inert={pausedCleanView || !controlsVisible} aria-label="Video controls">
                <div
                    ref={progressRef}
                    className="ytp-progress"
                    role="slider"
                    tabIndex={0}
                    aria-label="Video progress"
                    aria-valuemin={0}
                    aria-valuemax={Math.round(duration || 0)}
                    aria-valuenow={Math.round(currentTime)}
                    aria-valuetext={formatTime(currentTime) + " of " + formatTime(duration)}
                    onPointerDown={handleProgressDown}
                    onPointerMove={setProgressFromPointer}
                    onPointerUp={handleProgressUp}
                    onPointerCancel={handleProgressUp}
                    onPointerLeave={() => { if (!draggingRef.current) setHoverProgress((state) => ({...state, visible: false})); }}
                    onFocus={revealControls}
                >
                    <div className="ytp-track"><div className="ytp-buffered" style={{width: bufferedWidth + "%"}} /><div className="ytp-played" style={{width: playedWidth + "%"}} /></div>
                    <div className="ytp-knob" style={{left: playedWidth + "%"}} />
                    {hoverProgress.visible && <div className="ytp-tooltip" style={{left: hoverProgress.x}}>{formatTime(hoverProgress.time)}</div>}
                </div>

                <div className="ytp-controls-row">
                    <button type="button" className="ytp-button" aria-label={playing ? "Pause video" : "Play video"} title={playing ? "Pause (K)" : "Play (K)"} onClick={togglePlayback}>{icon(playing ? "pause" : "play")}</button>
                    <div className="ytp-volume">
                        <button type="button" className="ytp-button" aria-label={muted || volume === 0 ? "Unmute" : "Mute"} title={muted || volume === 0 ? "Unmute (M)" : "Mute (M)"} onClick={() => { toggleMute(); setVolumeExpanded((value) => !value); }}>{icon(muted || volume === 0 ? "muted" : "volume")}</button>
                        <input className="ytp-volume-slider" type="range" min={0} max={2} step={0.01} value={muted ? 0 : volume} aria-label="Volume" title={"Volume " + Math.round(volume * 100) + "%"} onChange={(event) => changeVolume(Number(event.target.value))} />
                    </div>
                    <span className="ytp-time" aria-live="off">{formatTime(currentTime)} / {formatTime(duration)}</span>
                    <div className="ytp-spacer" />

                    <button type="button" className="ytp-button ytp-track-button" aria-label={`Choose audio track, ${playerTrackGroups.audio.length} detected`} title={`Choose audio track (${playerTrackGroups.audio.length} detected)`} onClick={() => setTrackMenuType("audio")}>AUDIO{playerTrackGroups.audio.length > 0 ? " " + playerTrackGroups.audio.length : ""}</button>
                    {playerTrackGroups.video.length > 1 && <button type="button" className="ytp-button ytp-track-button" aria-label="Choose video track" title="Choose video track" onClick={() => setTrackMenuType("video")}>VIDEO {playerTrackGroups.video.length}</button>}

                    <button type="button" className="ytp-button ytp-track-button" aria-label={`Choose subtitles, ${playerTrackGroups.text.length} detected`} aria-pressed={captionsOn} title={`Choose subtitles (${playerTrackGroups.text.length} detected)`} onClick={toggleCaptions}><span style={{fontSize:12,fontWeight:800,letterSpacing:"-.5px",border:captionsOn?"1px solid #fff":"1px solid transparent",borderRadius:3,padding:"2px 3px"}}>CC{playerTrackGroups.text.length > 0 ? " " + playerTrackGroups.text.length : ""}</span></button>

                    <button type="button" className="ytp-button" aria-label={fullscreen ? "Exit fullscreen" : "Full screen"} title={fullscreen ? "Exit fullscreen (F)" : "Full screen (F)"} onClick={() => void toggleFullscreen()}>{icon(fullscreen ? "exitFullscreen" : "fullscreen")}</button>
                </div>
            </div>

            </div>
            {trackMenuType && <div className="ytp-modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setTrackMenuType(""); }}>
                <div className="ytp-modal" role="dialog" aria-modal="true" aria-labelledby="ytp-track-title">
                    <div className="ytp-modal-header">
                        <div id="ytp-track-title" className="ytp-modal-title">{trackMenuType === "audio" ? "Audio track" : trackMenuType === "video" ? "Video track" : "Subtitles"}</div>
                        <button type="button" className="ytp-button" aria-label="Close track selection" onClick={() => setTrackMenuType("")}>{icon("close")}</button>
                    </div>
                    <div className="divide-y divide-white/10">
                        {trackMenuType === "text" && <button
                            type="button"
                            className="flex w-full items-center gap-3 rounded px-2 py-3 text-left text-sm text-white hover:bg-white/5"
                            onClick={turnCaptionsOff}
                        >
                            <span className="min-w-0 flex-1">Off</span>
                            {!playerTrackGroups.text.some((track) => track.selected) && icon("check", 16)}
                        </button>}
                        {(playerTrackGroups[trackMenuType] || []).map((track) => (
                            <button
                                type="button"
                                key={track.id}
                                disabled={!track.supported}
                                title={!track.supported ? (track.reason || (isNativeMedia3 ? "This track is present in the file but this device cannot decode it." : "This track is present in the file but this browser cannot decode it.")) : track.label}
                                className="flex w-full items-center gap-3 rounded px-2 py-3 text-left text-sm text-white transition-colors hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-45"
                                onClick={() => selectPlayerTrack(trackMenuType, track)}
                            >
                                <span className="min-w-0 flex-1">
                                    <span className="block break-words">{track.label || track.language || "Unknown track"}</span>
                                    <span className={`mt-0.5 block text-[11px] font-semibold ${track.supported ? "text-[#75e0a9]" : "text-[#ffb1b5]"}`}>
                                        {track.supported
                                            ? (isNativeMedia3 ? "Playable on this device" : "Playable in this browser")
                                            : (isNativeMedia3 ? "Not supported on this device" : "Not supported in this browser")}
                                    </span>
                                    {!track.supported && <span className="mt-0.5 block text-[11px] text-[#ffb1b5]/80">{track.reason || (isNativeMedia3 ? "This track is present in the file but this device cannot decode it." : "This track is present in the file but this browser cannot decode it.")}</span>}
                                    {track.codec && <span className="mt-0.5 block text-[10px] text-white/45">{track.codec}</span>}
                                </span>
                                {track.selected && icon("check", 16)}
                            </button>
                        ))}
                        {!(playerTrackGroups[trackMenuType] || []).length && <p className="px-2 py-4 text-xs leading-5 text-white/55">{trackMenuType === "audio"
                            ? (isNativeMedia3 ? "Media3 did not report any audio tracks for this file. The source may still contain tracks that the extractor did not expose." : "The browser playback engine did not expose any audio tracks for this file. This does not prove that the source contains no audio tracks.")
                            : trackMenuType === "text"
                                ? (isNativeMedia3 ? "Media3 did not report any subtitle tracks for this file. The source may still contain formats that the extractor did not expose." : "The browser playback engine did not expose any subtitle tracks for this file. This does not prove that the source contains no embedded subtitles.")
                                : "No tracks were exposed by the current playback engine."}</p>}
                    </div>
                </div>
            </div>}
            {showShortcuts && <div className="ytp-modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setShowShortcuts(false); }}>
                <div className="ytp-modal" role="dialog" aria-modal="true" aria-labelledby="ytp-shortcuts-title">
                    <div className="ytp-modal-header"><div id="ytp-shortcuts-title" className="ytp-modal-title">Keyboard shortcuts</div><button type="button" className="ytp-button" aria-label="Close keyboard shortcuts" onClick={() => setShowShortcuts(false)}>{icon("close")}</button></div>
                    <div className="ytp-shortcuts">{[
                        [["Space"],"Tap: play / pause · hold: 2× speed"],[["K"],"Play / pause"],[["J"],"Rewind 10 seconds"],[["L"],"Forward 10 seconds"],[["←"],"Rewind 5 seconds"],[["→"],"Forward 5 seconds"],[["↑"],"Volume up 5%"],[["↓"],"Volume down 5%"],[["M"],"Mute / unmute"],[["F"],"Toggle fullscreen"],[["Esc"],"Close menus / exit fullscreen"],[["C"],"Toggle captions"],[["0–9"],"Jump to 0–90%"],[["Home"],"Jump to beginning"],[["End"],"Jump to end"],[[","],"Previous frame (paused)"],[["."],"Next frame (paused)"],[["Shift",","],"Decrease playback speed"],[["Shift","."],"Increase playback speed"],[["+ / −"],"Caption text size"],[["Shift","/"],"Show shortcuts"]
                    ].map((entry) => <div className="ytp-shortcut" key={entry[1]}><span>{entry[1]}</span><span className="ytp-keys">{entry[0].map((part) => <kbd key={part}>{part}</kbd>)}</span></div>)}</div>
                </div>
            </div>}
            </div>
        </div>
    );
}

/**
 * Resolve a signed stream URL and render the selected preview.
 * @returns {import("react").ReactElement}
 */
export default function ViewFile({active = true, onVideoFullscreenChange} = {}) {
    const location = useLocation();
    const viewRouteMatch = location.pathname.match(/^\/(?:view|s)\/([^/]+)\/?$/);
    const lastViewContextRef = useRef(null);
    if (viewRouteMatch) {
        lastViewContextRef.current = {
            routeId: decodeURIComponent(viewRouteMatch[1]),
            search: location.search,
        };
    }
    const routeId = viewRouteMatch
        ? decodeURIComponent(viewRouteMatch[1])
        : lastViewContextRef.current?.routeId ?? null;
    const searchParams = new URLSearchParams(
        viewRouteMatch ? location.search : lastViewContextRef.current?.search || "",
    );
    const navigate = useNavigate();
    const isNumericFileId = /^\d+$/.test(String(routeId || ""));
    const fileId = isNumericFileId ? routeId : null;
    // Keep legacy query-token links and support signed /view/{token} plus compact /s/{share_id} links.
    const publicToken = searchParams.get("public_token") || (!isNumericFileId ? routeId : null);

    // File navigation is supplied only when an authenticated dashboard file
    // was opened from a folder. Public share routes deliberately never receive
    // or expose this context.
    const fileNavigation = !publicToken && location.state?.fileNavigation?.version === 1
        ? location.state.fileNavigation
        : null;
    const navigationFiles = useMemo(() => Array.isArray(fileNavigation?.files)
        ? fileNavigation.files.filter((entry) => entry && entry.id !== undefined && entry.id !== null)
        : [], [fileNavigation?.files]);
    const navigationIndex = fileId
        ? navigationFiles.findIndex((entry) => String(entry.id) === String(fileId))
        : -1;
    const canNavigateFiles = Boolean(fileNavigation && navigationIndex >= 0 && navigationFiles.length > 1);
    const canReturnToFolder = Boolean(fileNavigation && typeof fileNavigation.directory === "string");
    const folderPath = String(fileNavigation?.directory || "").replaceAll("\\", "/").replace(/\/+$/, "");
    const folderName = folderPath.split("/").filter(Boolean).at(-1) || "Home";
    const folderButtonLabel = folderName.toLowerCase() === "home" ? "Home" : folderName;

    const navigateToFolder = () => {
        if (!canReturnToFolder) return;
        navigate(folderPathToRoute(fileNavigation.directory), {replace: true});
    };

    const navigateToFileIndex = useCallback((nextIndex) => {
        if (!canNavigateFiles || nextIndex < 0 || nextIndex >= navigationFiles.length) return;
        const nextFile = navigationFiles[nextIndex];
        if (!nextFile?.id) return;

        navigate(`/view/${encodeURIComponent(String(nextFile.id))}`, {
            state: {
                fileNavigation: {
                    ...fileNavigation,
                    currentIndex: nextIndex,
                },
            },
        });
    }, [canNavigateFiles, fileNavigation, navigate, navigationFiles]);

    
    const [publicFile, setPublicFile] = useState(null);
    const [publicFileError, setPublicFileError] = useState("");
    const [privateFileMetadata, setPrivateFileMetadata] = useState(null);
    const [privateFilePending, setPrivateFilePending] = useState(true);
    const [privateFileError, setPrivateFileError] = useState("");
    const [libraryActivity, setLibraryActivity] = useState(null);
    const [resumeLookup, setResumeLookup] = useState(null);
    const [favoriteSaving, setFavoriteSaving] = useState(false);
    const [favoriteError, setFavoriteError] = useState("");
    const favoriteBusyRef = useRef(false);
    const [downloadUrl, setDownloadUrl] = useState("");
    const [downloadPending, setDownloadPending] = useState(true);
    const [downloadError, setDownloadError] = useState("");
    const [sharePending, setSharePending] = useState(false);
    const [shareStatus, setShareStatus] = useState("");
    const [shareError, setShareError] = useState("");
    const [mobileActionsOpen, setMobileActionsOpen] = useState(false);
    const [previewActions, setPreviewActions] = useState(null);
    const shareCopyTimer = useRef(null);
    const mobileActionsRef = useRef(null);
    const registerPreviewActions = useCallback((actions) => setPreviewActions(actions), []);

    useEffect(() => {
        setMobileActionsOpen(false);
        setPreviewActions(null);
    }, [fileId, publicToken, location.pathname]);

    useEffect(() => {
        if (!mobileActionsOpen) return undefined;
        const handlePointerDown = (event) => {
            if (!mobileActionsRef.current?.contains(event.target)) setMobileActionsOpen(false);
        };
        const handleKeyDown = (event) => {
            if (event.key === "Escape") setMobileActionsOpen(false);
        };
        document.addEventListener("pointerdown", handlePointerDown);
        document.addEventListener("keydown", handleKeyDown);
        return () => {
            document.removeEventListener("pointerdown", handlePointerDown);
            document.removeEventListener("keydown", handleKeyDown);
        };
    }, [mobileActionsOpen]);
    const privateFile = privateFileMetadata?.routeId === String(fileId) ? privateFileMetadata : null;
    const name = searchParams.get("name") || publicFile?.name || privateFile?.name || "Untitled";
    useEffect(() => {
        if (!active || !fileId || publicToken || !privateFile) return undefined;
        let cancelled = false;
        setLibraryActivity(null);
        setFavoriteError("");
        const token = getToken();
        void waitForPlaybackCheckpoint(fileId, token)
            .then(() => {
                if (cancelled) return null;
                return updateFileActivity(fileId, {opened: true}, token);
            })
            .then(data => {
                if (cancelled || !data || token !== getToken()) return;
                setLibraryActivity(data);
                setResumeLookup({fileId, position: Number(data.position_seconds) || 0, available: true});
            })
            .catch(() => {
                if (cancelled) return;
                setFavoriteError("Library unavailable. Reopen the file to retry.");
                // Do not overwrite a saved checkpoint that could not be read.
                setResumeLookup({fileId, position: 0, available: false});
            });
        return () => { cancelled = true; };
    }, [active, fileId, publicToken, privateFile]);

    const toggleFavorite = async () => {
        if (!libraryActivity || favoriteBusyRef.current || !fileId || publicToken) return;
        favoriteBusyRef.current = true;
        setFavoriteSaving(true);
        setFavoriteError("");
        const token = getToken();
        try {
            const result = await updateFileActivity(fileId, {favorite: !libraryActivity.favorite}, token);
            if (token === getToken()) setLibraryActivity(result);
        } catch (err) { setFavoriteError(err.message); }
        finally { favoriteBusyRef.current = false; setFavoriteSaving(false); }
    };
    const kind = searchParams.get("kind") || getFileKind(publicFile?.name || privateFile?.name || name);
    // Video previews reserve left/right arrows: they must not seek or switch files.
    // Other preview types keep the folder's previous/next-file keyboard navigation.
    useEffect(() => {
        if (!active || (kind !== "video" && !canNavigateFiles)) return undefined;

        const handleFolderArrowKeys = (event) => {
            if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;

            const target = event.target;
            if (target instanceof HTMLElement && (
                target.isContentEditable
                || target.closest("input, textarea, select, [contenteditable='true']")
            )) return;

            // Let the VideoPlayer's window-level handler consume these keys as
            // five-second seeks. Never route them to previous/next file navigation.
            if (kind === "video") return;

            if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;

            event.preventDefault();
            event.stopPropagation();
            event.stopImmediatePropagation();
            navigateToFileIndex(navigationIndex + (event.key === "ArrowRight" ? 1 : -1));
        };

        document.addEventListener("keydown", handleFolderArrowKeys, true);
        return () => document.removeEventListener("keydown", handleFolderArrowKeys, true);
    }, [active, canNavigateFiles, kind, navigationIndex, navigateToFileIndex]);
    const isNativeAndroidVideo = kind === "video"
        && typeof window.AndroidTransfers?.openNativeVideo === "function";
    const [isVideoFullscreen, setIsVideoFullscreen] = useState(false);
    const handleVideoFullscreenChange = useCallback((fullscreen) => {
        setIsVideoFullscreen(Boolean(fullscreen));
        onVideoFullscreenChange?.(Boolean(fullscreen));
    }, [onVideoFullscreenChange]);

    useEffect(() => () => onVideoFullscreenChange?.(false), [onVideoFullscreenChange]);

    // Let the Android TextureView behind the WebView show through the video
    // player. Restore the original document backgrounds when the viewer closes
    // or the user navigates to a non-video preview.
    useEffect(() => {
        if (!active || !isNativeAndroidVideo) return undefined;
        const previousBodyBackground = document.body.style.backgroundColor;
        const previousRootBackground = document.documentElement.style.backgroundColor;
        document.body.style.backgroundColor = "transparent";
        document.documentElement.style.backgroundColor = "transparent";
        return () => {
            document.body.style.backgroundColor = previousBodyBackground;
            document.documentElement.style.backgroundColor = previousRootBackground;
        };
    }, [active, isNativeAndroidVideo]);

    useEffect(() => {
        if (publicToken || !fileId) {
            setPrivateFilePending(false);
            setPrivateFileError("");
            return undefined;
        }

        let cancelled = false;
        const controller = new AbortController();
        const sessionToken = getToken();
        setPrivateFilePending(true);
        setPrivateFileError("");
        setPrivateFileMetadata(null);

        if (!sessionToken) {
            setPrivateFileError("Sign in to open this file.");
            setPrivateFilePending(false);
            return () => controller.abort();
        }

        (async () => {
            try {
                const response = await fetch(
                    `${API_URL}/auth/file/${encodeURIComponent(fileId)}/metadata`,
                    {
                        headers: {Authorization: `Bearer ${sessionToken}`},
                        signal: controller.signal,
                        cache: "no-store",
                    },
                );
                const data = await response.json().catch(() => ({}));
                if (response.status === 401) {
                    if (getToken() === sessionToken && endAuthSession(sessionToken)) navigate("/");
                    return;
                }
                if (!response.ok) throw new Error(data.detail || "Could not load this file's metadata.");
                if (!data.name) throw new Error("The server did not return file metadata.");
                if (!cancelled) setPrivateFileMetadata({...data, routeId: String(fileId)});
            } catch (error) {
                if (!cancelled && error?.name !== "AbortError") {
                    setPrivateFileError(error instanceof Error ? error.message : "Could not load this file's metadata.");
                }
            } finally {
                if (!cancelled) setPrivateFilePending(false);
            }
        })();

        return () => {
            cancelled = true;
            controller.abort();
        };
    }, [fileId, navigate, publicToken]);

    useEffect(() => {
        if (!publicToken) {
            setPublicFile(null);
            setPublicFileError("");
            return;
        }

        let cancelled = false;
        setPublicFile(null);
        setPublicFileError("");

        (async () => {
            try {
                const response = await fetch(`${API_URL}/public/metadata/${encodeURIComponent(publicToken)}`);
                const data = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(data.detail || "Could not open this shared file.");
                if (!data.name) throw new Error("The public link did not return file information.");
                if (!cancelled) setPublicFile(data);
            } catch (err) {
                if (!cancelled) setPublicFileError(err instanceof Error ? err.message : "Could not open this shared file.");
            }
        })();

        return () => {
            cancelled = true;
        };
    }, [publicToken]);

    // Resolve a signed attachment URL, then let the browser handle the transfer.
    useEffect(() => {
        let cancelled = false;
        setDownloadUrl("");
        setDownloadError("");

        if (publicToken) {
            if (publicFile) {
                setDownloadUrl(`${API_URL}/public/download/${encodeURIComponent(publicToken)}`);
                setDownloadPending(false);
            } else if (publicFileError) {
                setDownloadError(publicFileError);
                setDownloadPending(false);
            } else {
                setDownloadPending(true);
            }
            return () => { cancelled = true; };
        }

        if (!fileId) {
            if (active) setDownloadError("No file was selected.");
            setDownloadPending(false);
            return () => { cancelled = true; };
        }

        const sessionToken = getToken();
        if (!sessionToken) {
            setDownloadError("Sign in to download this file.");
            setDownloadPending(false);
            return () => { cancelled = true; };
        }

        // A private file in the Android app is written through the native
        // Downloads provider. Do not ask WebView to fetch the large file.
        if (typeof window.AndroidTransfers?.downloadFile === "function") {
            if (privateFilePending) {
                setDownloadPending(true);
                return () => { cancelled = true; };
            }
            if (!privateFile) {
                setDownloadError(privateFileError || "Could not load this file's metadata.");
                setDownloadPending(false);
                return () => { cancelled = true; };
            }
            setDownloadUrl("native://downloads");
            setDownloadPending(false);
            return () => { cancelled = true; };
        }

        setDownloadPending(true);
        (async () => {
            try {
                const response = await fetch(`${API_URL}/auth/file/${encodeURIComponent(fileId)}/download-link`, {
                    method: "POST",
                    headers: {Authorization: `Bearer ${sessionToken}`},
                });
                const data = await response.json().catch(() => ({}));
                if (cancelled || getToken() !== sessionToken) return;
                if (response.status === 401) {
                    if (endAuthSession(sessionToken)) navigate("/");
                    return;
                }
                if (!response.ok) throw new Error(data.detail || "Could not prepare the download.");
                if (!data.public_token) throw new Error("The server did not return a download token.");
                setDownloadUrl(`${API_URL}/public/download/${encodeURIComponent(data.public_token)}`);
            } catch (error) {
                if (!cancelled) setDownloadError(error instanceof Error ? error.message : "Could not prepare the download.");
            } finally {
                if (!cancelled) setDownloadPending(false);
            }
        })();

        return () => { cancelled = true; };
    }, [active, fileId, navigate, privateFile, privateFileError, privateFilePending, publicFile, publicFileError, publicToken]);

    const startBrowserDownload = useCallback(() => {
        if (!publicToken && typeof window.AndroidTransfers?.downloadFile === "function" && fileId) {
            const token = getToken();
            if (!token || !privateFile?.name) {
                setDownloadError("The signed-in session or file name is unavailable.");
                return;
            }
            window.AndroidTransfers.downloadFile(String(fileId), String(privateFile.name), token);
            return;
        }

        if (!downloadUrl) return;
        const anchor = document.createElement("a");
        anchor.href = downloadUrl;
        anchor.rel = "noreferrer";
        anchor.style.display = "none";
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
    }, [downloadUrl, fileId, privateFile, publicToken]);

    /** @type {[VideoSource | null, import("react").Dispatch<import("react").SetStateAction<VideoSource | null>>]} */
    const [videoSource, setSource] = useState(null);
    const sourceKey = publicToken ? "public:" + publicToken : "private:" + fileId;
    const source = videoSource?.key === sourceKey ? videoSource : null;
    const [status, setStatus] = useState("Preparing video…");
    const [error, setError] = useState("");
    const [copyStatus, setCopyStatus] = useState("");
    const copyTimer = useRef(null);

    // Backspace returns to the previous page/folder, unless the user is editing text.
    useEffect(() => {
        /**
         * Navigate back from the viewer unless a text-editing control has focus.
         * @param {KeyboardEvent} event
         * @returns {void}
         */
        const handleKeyDown = (event) => {
            if (!active || event.key !== "Backspace" || event.altKey || event.ctrlKey || event.metaKey) return;

            const target = event.target;
            const tagName = target?.tagName?.toLowerCase();
            const isTextEntry = tagName === "input" || tagName === "textarea" || tagName === "select" || target?.isContentEditable;

            if (isTextEntry) return;

            event.preventDefault();

            // DashboardPage records the exact folder route before opening a file.
            // Navigate to it directly instead of relying on an arbitrary history
            // entry, which can leave the hidden dashboard on a stale route.
            let returnPath = "/home";
            try {
                const saved = JSON.parse(sessionStorage.getItem(DASHBOARD_SELECTION_STORAGE_KEY) || "null");
                if (saved && typeof saved.pathname === "string") {
                    const candidate = saved.pathname;
                    if (candidate === "/home" || candidate.startsWith("/home/")) {
                        returnPath = candidate;
                    }
                }
            } catch {
                // The root dashboard remains the safe fallback for invalid session data.
            }
            // PDF.js can leave the SPA renderer in a blank state in this app.
            // A clean document navigation is equivalent to the manual refresh that
            // restores the dashboard, while sessionStorage keeps the folder and
            // selection snapshot available to the dashboard on its next mount.
            // Do not reload while browser-owned uploads still hold File objects:
            // those transfers cannot survive a page unload.
            const browserTransfers = window.__storeLimitlessUploadTransfers;
            const hasActiveBrowserUploads = browserTransfers instanceof Map
                && Array.from(browserTransfers.values()).some((transfer) =>
                    transfer?.cancelToken && !transfer.cancelToken.cancelled
                );

            if (kind === "pdf" && !hasActiveBrowserUploads) {
                window.location.replace(returnPath);
                return;
            }

            navigate(returnPath, {replace: true});
        };

        window.addEventListener("keydown", handleKeyDown);
        return () => window.removeEventListener("keydown", handleKeyDown);
    }, [active, kind, navigate]);

    const createPublicShareId = useCallback(async () => {
        if (!fileId) throw new Error("Open an owned file to create a public link.");

        const sessionToken = getToken();
        if (!sessionToken) throw new Error("Sign in to create a public link.");

        const response = await fetch(
            `${API_URL}/auth/file/${encodeURIComponent(fileId)}/public-link`,
            {
                method: "POST",
                headers: {Authorization: `Bearer ${sessionToken}`},
            },
        );
        const data = await response.json().catch(() => ({}));

        if (response.status === 401) {
            if (getToken() === sessionToken && endAuthSession(sessionToken)) navigate("/");
            throw new Error("Your login session has expired.");
        }
        if (!response.ok) throw new Error(data.detail || "Could not create a public link.");
        if (typeof data.share_id !== "string" || !data.share_id) {
            throw new Error("The server did not return a short share ID. Update the backend and try again.");
        }

        return data.share_id;
    }, [fileId, navigate]);

    const copyShareLink = useCallback(async () => {
        if (sharePending) return;

        setSharePending(true);
        setShareStatus("");
        setShareError("");

        try {
            let shareUrl;
            if (publicToken && location.pathname.startsWith("/s/")) {
                // A recipient can re-share the same durable short link without logging in.
                shareUrl = publicShareUrl(`/s/${encodeURIComponent(routeId)}`);
            } else if (fileId && !publicToken) {
                const shareId = await createPublicShareId();
                shareUrl = publicShareUrl(`/s/${encodeURIComponent(shareId)}`);
            } else {
                throw new Error("This legacy public link cannot be shortened from the viewer.");
            }

            const copied = await copyTextToClipboard(shareUrl);
            setShareStatus(copied ? "Copied!" : "Copy failed");
            if (!copied) setShareError("The browser did not allow clipboard access.");
        } catch (error) {
            setShareStatus("Share failed");
            setShareError(error instanceof Error ? error.message : "Could not create a public link.");
        } finally {
            setSharePending(false);
            clearTimeout(shareCopyTimer.current);
            shareCopyTimer.current = window.setTimeout(() => {
                setShareStatus("");
                setShareError("");
            }, 3500);
        }
    }, [createPublicShareId, fileId, location.pathname, publicToken, routeId, sharePending]);

    const copyStreamLink = useCallback(async () => {
        let streamUrl = source?.streamUrl;
        if (!streamUrl) return;

        try {
            if (fileId && !publicToken) {
                // Never copy a private/session-bound URL. Use the permanent short public ID.
                const shareId = await createPublicShareId();
                streamUrl = publicMediaUrl(`/public/stream/${encodeURIComponent(shareId)}`);
            } else if (publicToken && location.pathname.startsWith("/s/")) {
                streamUrl = publicMediaUrl(`/public/stream/${encodeURIComponent(routeId)}`);
            }

            const copied = await copyTextToClipboard(streamUrl);
            setCopyStatus(copied ? "Copied!" : "Copy failed");
        } catch (error) {
            console.error("Could not copy the public stream URL:", error);
            setCopyStatus("Copy failed");
        }

        clearTimeout(copyTimer.current);
        copyTimer.current = window.setTimeout(() => setCopyStatus(""), 2500);
    }, [createPublicShareId, fileId, location.pathname, publicToken, routeId, source?.streamUrl]);

    useEffect(() => () => {
        clearTimeout(copyTimer.current);
        clearTimeout(shareCopyTimer.current);
    }, []);

    useEffect(() => {
        if (kind !== "video") return;

        let cancelled = false;
        setSource(null);
        setStatus("Preparing video…");
        setError("");

        if (publicToken) {
            setSource({key: sourceKey, streamUrl: `${API_URL}/public/stream/${encodeURIComponent(publicToken)}`});
            return () => {
                cancelled = true;
            };
        }

        const token = getToken();
        if (!token) {
            navigate("/");
            return () => {
                cancelled = true;
            };
        }

        (async () => {
            try {
                const response = await fetch(`${API_URL}/auth/file/${fileId}/private-stream-link`, {
                    method: "POST", headers: {Authorization: `Bearer ${token}`},
                });
                if (response.status === 401) {
                    if (getToken() === token && endAuthSession(token)) navigate("/");
                    return;
                }
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || "Could not open this file.");
                if (!data.public_token) throw new Error("The server did not return a public stream token.");
                if (!cancelled) setSource({key: sourceKey, streamUrl: `${API_URL}/public/stream/${data.public_token}`});
            } catch (err) {
                if (!cancelled) setError(err.message || "Could not open this file.");
            }
        })();

        return () => {
            cancelled = true;
        };
    }, [fileId, kind, navigate, publicToken, sourceKey]);

    return (<div className={`absolute inset-0 z-10 flex h-screen flex-col ${kind === "video" && typeof window.AndroidTransfers?.openNativeVideo === "function" ? "bg-transparent" : "bg-[#0b0f0c]"} text-[#f3f7f4]`}
                 style={{
                     fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif",
                     visibility: active ? "visible" : "hidden",
                     pointerEvents: active ? "auto" : "none",
                 }}>
        <header className={`relative z-30 flex min-h-14 shrink-0 items-center gap-2 border-b border-[#243229] bg-[#0b0f0c] px-3 py-2.5 sm:gap-3 sm:px-5 ${isVideoFullscreen && kind === "video" ? "hidden" : ""}`}>
            {canReturnToFolder && <button
                type="button"
                onClick={navigateToFolder}
                aria-label={`Back to ${folderButtonLabel}`}
                title={`Back to ${folderButtonLabel}`}
                className="flex h-8 max-w-40 shrink-0 items-center gap-1.5 rounded-md border border-[#344239] px-2 text-xs font-medium text-[#c5d0c8] transition-colors hover:border-[#3ecf8e]/50 hover:bg-white/5 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#3ecf8e]"
            >
                <span className="material-symbols-outlined shrink-0 text-[18px]" aria-hidden="true">arrow_back</span>
                <span className="min-w-0 truncate">{folderButtonLabel}</span>
            </button>}
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[#3ecf8e]/20 bg-[#3ecf8e]/10 text-[#3ecf8e]">
                <span className="material-symbols-outlined text-[19px]"
                      aria-hidden="true">{kind === "pdf" ? "picture_as_pdf" : kind === "image" ? "image" : kind === "text" ? "code" : kind === "markdown" ? "article" : kind === "audio" ? "audio_file" : "movie"}</span>
            </div>
            {kind === "video"
                ? <VideoTitleMarquee name={name}/>
                : <h1 className="min-w-0 flex-1 truncate whitespace-nowrap text-sm font-medium leading-5" title={name}>{name}</h1>}

            {canNavigateFiles && <div role="group" aria-label="Folder file navigation" className="flex shrink-0 items-center gap-1 rounded-lg border border-[#344239] bg-[#111813] px-1">
                <button
                    type="button"
                    onClick={() => navigateToFileIndex(navigationIndex - 1)}
                    disabled={navigationIndex <= 0}
                    aria-label="Previous file"
                    title={navigationIndex > 0 ? `Previous: ${navigationFiles[navigationIndex - 1]?.name || "file"} (←)` : "First file in folder"}
                    className="flex h-8 w-8 items-center justify-center rounded-md text-[#c5d0c8] transition-colors hover:bg-white/10 hover:text-white disabled:cursor-not-allowed disabled:opacity-30"
                >
                    <span className="material-symbols-outlined text-[20px]" aria-hidden="true">chevron_left</span>
                </button>
                <span className="min-w-[42px] text-center text-[11px] tabular-nums text-[#9ba99f]" aria-live="polite">
                    {navigationIndex + 1} / {navigationFiles.length}
                </span>
                <button
                    type="button"
                    onClick={() => navigateToFileIndex(navigationIndex + 1)}
                    disabled={navigationIndex >= navigationFiles.length - 1}
                    aria-label="Next file"
                    title={navigationIndex < navigationFiles.length - 1 ? `Next: ${navigationFiles[navigationIndex + 1]?.name || "file"} (→)` : "Last file in folder"}
                    className="flex h-8 w-8 items-center justify-center rounded-md text-[#c5d0c8] transition-colors hover:bg-white/10 hover:text-white disabled:cursor-not-allowed disabled:opacity-30"
                >
                    <span className="material-symbols-outlined text-[20px]" aria-hidden="true">chevron_right</span>
                </button>
            </div>}

            {fileId && !publicToken && privateFile && <button type="button" aria-label={libraryActivity?.favorite ? "Remove favorite" : "Add favorite"} aria-pressed={Boolean(libraryActivity?.favorite)} title={favoriteError || (libraryActivity?.favorite ? "Remove favorite" : "Add favorite")} disabled={!libraryActivity || favoriteSaving}
                onClick={() => void toggleFavorite()} className={"flex h-8 w-8 shrink-0 items-center justify-center rounded-md hover:bg-white/10 disabled:opacity-40 " + (libraryActivity?.favorite ? "text-[#eec666]" : "text-[#aaa]")}>
                <span className="material-symbols-outlined text-[20px]" style={{fontVariationSettings: "'FILL' " + (libraryActivity?.favorite ? 1 : 0)}}>star</span>
            </button>}
            <div className="hidden shrink-0 items-center gap-2 lg:flex">
                {previewActions?.saveError && <span role="alert" className="max-w-56 truncate text-xs text-[#ff7278]" title={previewActions.saveError}>{previewActions.saveError}</span>}
                <button type="button" onClick={startBrowserDownload} disabled={downloadPending || !downloadUrl}
                        title={downloadError || (downloadPending ? "Preparing download" : "Download this file")}
                        className={`flex shrink-0 items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#3ecf8e] ${downloadUrl && !downloadPending ? "border-[#2e8058] bg-[#17643d] text-white hover:bg-[#1d794a]" : "cursor-not-allowed border-[#3a3a3a] bg-[#252525] text-[#808080]"}`}>
                    <span className={`material-symbols-outlined text-[17px]${downloadPending ? " animate-spin" : ""}`} aria-hidden="true">{downloadPending ? "progress_activity" : "download"}</span>
                    {downloadPending ? "Preparing…" : "Download"}
                </button>
                {((fileId && !publicToken) || (publicToken && location.pathname.startsWith("/s/"))) && <button
                    type="button" onClick={copyShareLink}
                    disabled={sharePending || (Boolean(fileId && !publicToken) && (privateFilePending || !privateFile))}
                    title={shareError || "Copy a short public view link"} aria-live="polite"
                    className="flex shrink-0 items-center gap-1.5 rounded-md border border-[#2e8058] bg-[#17643d] px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#1d794a] disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#3ecf8e]">
                    <span className="material-symbols-outlined text-[17px]" aria-hidden="true">{sharePending ? "progress_activity" : shareStatus === "Copied!" ? "check" : "share"}</span>
                    {sharePending ? "Sharing…" : shareStatus || "Share"}
                </button>}
                {source?.streamUrl && kind === "video" && <button
                    type="button" onClick={copyStreamLink}
                    title="Copy a short public stream URL to open in VLC" aria-live="polite"
                    className="flex shrink-0 items-center gap-2 rounded-md border border-[#3a3a3a] px-3 py-1.5 text-xs text-[#fafafa] transition-colors hover:bg-[#2a2a2a] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#3ecf8e]">
                    <span className="material-symbols-outlined text-[17px]" aria-hidden="true">{copyStatus === "Copied!" ? "check" : copyStatus === "Copy failed" ? "error" : "content_copy"}</span>
                    {copyStatus || "Copy stream URL"}
                </button>}
                {previewActions?.canEdit && (previewActions.editing ? <>
                    <button type="button" onClick={previewActions.onCancel} disabled={previewActions.saving}
                            className="rounded-md border border-[#3a3a3a] px-3 py-1.5 text-xs text-[#c6d2ca] hover:bg-white/5 disabled:opacity-50">Cancel</button>
                    <button type="button" onClick={() => void previewActions.onSave()} disabled={previewActions.saving}
                            className="flex items-center gap-1.5 rounded-md border border-[#2e8058] bg-[#17643d] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#1d794a] disabled:cursor-wait disabled:opacity-60">
                        {previewActions.saving && <span className="material-symbols-outlined animate-spin text-[15px]" aria-hidden="true">progress_activity</span>}
                        {previewActions.saving ? "Saving…" : "Save"}
                    </button>
                </> : <button type="button" onClick={previewActions.onEdit}
                             className="rounded-md border border-[#3a3a3a] px-3 py-1.5 text-xs text-[#e7eee9] hover:border-[#3ecf8e]/50 hover:bg-white/5">Edit</button>)}
                <ThemeToggle className="ml-1"/>
            </div>

            <div className="relative shrink-0 lg:hidden" ref={mobileActionsRef}>
                <button type="button" aria-label="More file actions" aria-haspopup="menu" aria-expanded={mobileActionsOpen}
                        onClick={() => setMobileActionsOpen((open) => !open)}
                        className="flex h-9 w-9 items-center justify-center rounded-md border border-[#344239] text-[#e7eee9] transition-colors hover:bg-white/5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#3ecf8e]">
                    <span className="material-symbols-outlined" aria-hidden="true">more_vert</span>
                </button>
                {mobileActionsOpen && <div role="menu" aria-label="File actions"
                    className="absolute right-0 top-full mt-2 w-56 overflow-hidden rounded-lg border border-[#344239] bg-[#151d18] p-1.5 shadow-xl shadow-black/40">
                    <button role="menuitem" type="button" onClick={() => { setMobileActionsOpen(false); startBrowserDownload(); }}
                            disabled={downloadPending || !downloadUrl}
                            className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left text-sm text-[#e7eee9] hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-45">
                        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">{downloadPending ? "progress_activity" : "download"}</span>
                        {downloadPending ? "Preparing download…" : "Download"}
                    </button>
                    {((fileId && !publicToken) || (publicToken && location.pathname.startsWith("/s/"))) && <button
                        role="menuitem" type="button" onClick={() => { setMobileActionsOpen(false); void copyShareLink(); }}
                        disabled={sharePending || (Boolean(fileId && !publicToken) && (privateFilePending || !privateFile))}
                        className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left text-sm text-[#e7eee9] hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-45">
                        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">share</span>
                        {sharePending ? "Sharing…" : shareStatus || "Share / Copy link"}
                    </button>}
                    {source?.streamUrl && kind === "video" && <button role="menuitem" type="button"
                        onClick={() => { setMobileActionsOpen(false); void copyStreamLink(); }}
                        className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left text-sm text-[#e7eee9] hover:bg-white/5">
                        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">content_copy</span>
                        {copyStatus || "Copy stream URL"}
                    </button>}
                    {previewActions?.canEdit && <div className="my-1 border-t border-[#344239]" />}
                    {previewActions?.canEdit && (previewActions.editing ? <>
                        <button role="menuitem" type="button" onClick={() => { setMobileActionsOpen(false); void previewActions.onSave(); }}
                                disabled={previewActions.saving}
                                className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left text-sm text-[#e7eee9] hover:bg-white/5 disabled:opacity-45">
                            <span className="material-symbols-outlined text-[18px]" aria-hidden="true">save</span>
                            {previewActions.saving ? "Saving…" : "Save"}
                        </button>
                        <button role="menuitem" type="button" onClick={() => { setMobileActionsOpen(false); previewActions.onCancel(); }}
                                disabled={previewActions.saving}
                                className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left text-sm text-[#e7eee9] hover:bg-white/5 disabled:opacity-45">
                            <span className="material-symbols-outlined text-[18px]" aria-hidden="true">close</span>
                            Cancel editing
                        </button>
                    </> : <button role="menuitem" type="button" onClick={() => { setMobileActionsOpen(false); previewActions.onEdit(); }}
                                 className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left text-sm text-[#e7eee9] hover:bg-white/5">
                        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">edit</span>
                        Edit
                    </button>)}
                    {previewActions?.saveError && <div role="alert" className="border-t border-[#344239] px-3 py-2 text-xs text-[#ff7278]">{previewActions.saveError}</div>}
                </div>}
            </div>
            <ThemeToggle className="ml-auto lg:hidden"/>
        </header>

        <main className="min-h-0 flex-1 overflow-hidden p-0">
            {fileId && !publicToken && privateFilePending ? (
                <div className="flex h-full flex-col items-center justify-center gap-3 text-sm text-[#898989]">
                    <span className="material-symbols-outlined animate-spin text-[32px]" aria-hidden="true">progress_activity</span>
                    Preparing file…
                </div>
            ) : fileId && !publicToken && privateFileError ? (
                <div className="flex h-full flex-col items-center justify-center gap-2 px-6 text-center">
                    <span className="material-symbols-outlined text-[40px] text-[#ff6369]" aria-hidden="true">error</span>
                    <p className="text-sm text-[#ff6369]">{privateFileError}</p>
                </div>
            ) : publicToken && !publicFile && !publicFileError ? (
                <div className="flex h-full flex-col items-center justify-center gap-3 text-sm text-[#898989]">
                    <span className="material-symbols-outlined animate-spin text-[32px]" aria-hidden="true">progress_activity</span>
                    Preparing shared file…
                </div>
            ) : publicToken && publicFileError ? (
                <div className="flex h-full flex-col items-center justify-center gap-2 px-6 text-center">
                    <span className="material-symbols-outlined text-[40px] text-[#ff6369]" aria-hidden="true">error</span>
                    <p className="text-sm text-[#ff6369]">{publicFileError}</p>
                </div>
            ) : kind === "text" || kind === "markdown" ? <FileContentPreview fileId={fileId} fileName={publicFile?.name || privateFile?.name || name} kind={kind} navigate={navigate} publicToken={publicToken} onRegisterActions={registerPreviewActions}/> : kind === "image" ? <MediaPreview fileId={fileId} navigate={navigate} type="image" fileName={name} publicToken={publicToken} active={active}/> : kind === "pdf" ?
                <MediaPreview fileId={fileId} navigate={navigate} type="pdf" fileName={name} publicToken={publicToken} active={active}/> : kind === "audio" ?
                    <MediaPreview fileId={fileId} navigate={navigate} type="audio" fileName={name} publicToken={publicToken} active={active}/> : kind !== "video" ? (
                        <div className="flex h-full flex-col items-center justify-center gap-2 text-center text-[#898989]">
                            <span className="material-symbols-outlined text-[40px] text-[#4d4d4d]" aria-hidden="true">visibility_off</span>
                            <p className="text-sm text-[#fafafa]">Preview isn't available for this file type yet.</p>
                        </div>) : error ? (<div className="flex h-full flex-col items-center justify-center gap-2 text-center">
                        <span className="material-symbols-outlined text-[40px] text-[#ff6369]" aria-hidden="true">error</span>
                        <p className="text-sm text-[#ff6369]">{error}</p>
                    </div>) : !publicToken && fileId && resumeLookup?.fileId !== fileId ? (<div className="flex h-full flex-col items-center justify-center gap-3 text-sm text-[#898989]">
                        <span className="material-symbols-outlined animate-spin text-[32px]" aria-hidden="true">progress_activity</span>
                        Restoring playback position…
                    </div>) : !source ? (<div className="flex h-full flex-col items-center justify-center gap-3 text-sm text-[#898989]">
                        <span className="material-symbols-outlined animate-spin text-[32px]" aria-hidden="true">progress_activity</span>
                        {status}
                    </div>) : (<div className="flex h-full w-full min-h-0 flex-col">
                        {!publicToken && resumeLookup?.available === false && <p role="status" className="shrink-0 px-3 py-1 text-xs text-[#eec666]">Saved playback position unavailable. Playback history will not be updated in this session.</p>}
                        <div className="min-h-0 min-w-0 flex-1">
                            <VideoPlayer
                                key={source.streamUrl}
                                file={{name}}
                                streamUrl={source.streamUrl}
                                heightClass="h-full"
                                active={active}
                                onFullscreenChange={handleVideoFullscreenChange}
                                activityFileId={!publicToken && resumeLookup?.available ? fileId : null}
                                resumeAt={publicToken ? 0 : resumeLookup?.position || 0}
                            />
                        </div>
                    </div>)}
        </main>
    </div>);
}
