import {lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState} from "react";
import {useLocation, useNavigate} from "react-router-dom";
import FileContentPreview, {MediaPreview} from "./FileContentPreview.jsx";
import {queuePlaybackCheckpoint, updateFileActivity, waitForPlaybackCheckpoint} from "./LibraryModal.jsx";
import {endAuthSession, folderPathToRoute, getFileKind, getToken} from "../utils.js";
import {API_URL, publicShareUrl} from "../../../api.js";
import {previewReturnAction, historyIndex} from "../../../androidBackNavigation.js";
import {openFileWith} from "../openWith.js";
import {ThemeToggle} from "../../../ThemeContext.jsx";
import {VideoPlayer} from "./VideoPlayer.jsx";
import {previewMetadataHint, previewLoadingHint} from "./previewMetadata.js";
export {VideoPlayer} from "./VideoPlayer.jsx";
const OfficeDocumentViewer = lazy(() => import("./OfficeDocumentViewer.jsx"));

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
    const canReturnToFolder = !publicToken && Boolean(fileNavigation || location.state?.returnTo || fileId);
    const folderPath = String(location.state?.returnTo || fileNavigation?.directory || "").replaceAll("\\", "/").replace(/\/+$/, "");
    let folderName = folderPath.split("/").filter(Boolean).at(-1) || "Home";
    try { folderName = decodeURIComponent(folderName); } catch { /* keep the literal name */ }
    const folderButtonLabel = folderName.toLowerCase() === "home" ? "Home" : folderName;



    const navigateToFileIndex = useCallback((nextIndex) => {
        if (!canNavigateFiles || nextIndex < 0 || nextIndex >= navigationFiles.length) return;
        const nextFile = navigationFiles[nextIndex];
        if (!nextFile?.id) return;

        navigate(`/view/${encodeURIComponent(String(nextFile.id))}`, {
            replace: true,
            state: {
                ...location.state,
                fileNavigation: {
                    ...fileNavigation,
                    currentIndex: nextIndex,
                },
            },
        });
    }, [canNavigateFiles, fileNavigation, location.state, navigate, navigationFiles]);

    
    const [publicFileMetadata, setPublicFile] = useState(null);
    const publicFile = publicToken && publicFileMetadata?.routeToken === publicToken ? publicFileMetadata : null;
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
    const [openWithPending, setOpenWithPending] = useState(false);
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
    const navigateToFolder = useCallback(() => {
        const fallback = publicToken ? "/" : folderPathToRoute(fileNavigation?.directory || privateFile?.directory || "/home");
        const action = previewReturnAction(publicToken ? null : location.state, historyIndex(window.history.state), fallback);
        if (action.type === "history") navigate(-1);
        else navigate(action.to, {replace: true});
    }, [fileNavigation?.directory, privateFile?.directory, publicToken, location.state, navigate]);
    const previewMetadata = previewMetadataHint({fileId, publicToken, privateFile, publicFile, navigationEntry: navigationFiles[navigationIndex], routeHint: location.state?.previewMetadata});
    const name = searchParams.get("name") || previewMetadata?.name || "Untitled";
    useEffect(() => {
        if (!active) {
            setResumeLookup(null);
            return undefined;
        }
        if (!fileId || publicToken || !privateFile) return undefined;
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
                setResumeLookup({
                    fileId,
                    position: Number(data.position_seconds) || 0,
                    resumeState: data.resume_state && typeof data.resume_state === "object" ? data.resume_state : null,
                    available: true,
                });
            })
            .catch(() => {
                if (cancelled) return;
                setFavoriteError("Library unavailable. Reopen the file to retry.");
                // Do not overwrite a saved checkpoint that could not be read.
                setResumeLookup({fileId, position: 0, available: false});
            });
        return () => { cancelled = true; };
    }, [active, fileId, publicToken, privateFile]);

    // Scroll/page/slide/zoom state is sent as a tiny debounced checkpoint. Keep
    // the final pending sample on pagehide and before switching to another file.
    const resumeWriterRef = useRef({key: null, latest: null, lastSent: "", timer: null});
    const flushResumeState = useCallback(() => {
        const writer = resumeWriterRef.current;
        if (writer.timer !== null) {
            window.clearTimeout(writer.timer);
            writer.timer = null;
        }
        if (!fileId || publicToken || resumeLookup?.available !== true || !writer.latest) return;
        const token = getToken();
        if (!token || writer.key !== JSON.stringify([token, String(fileId)])) return;
        const serialized = JSON.stringify(writer.latest);
        if (serialized === writer.lastSent) return;
        writer.lastSent = serialized;
        void queuePlaybackCheckpoint(fileId, {resume_state: writer.latest}, token).catch(() => {
            if (resumeWriterRef.current.key === writer.key && resumeWriterRef.current.lastSent === serialized) {
                resumeWriterRef.current.lastSent = "";
            }
        });
    }, [fileId, publicToken, resumeLookup?.available]);

    const saveResumeState = useCallback((state, immediate = false) => {
        if (!active || !fileId || publicToken || resumeLookup?.fileId !== fileId || resumeLookup?.available !== true ||
            !state || typeof state !== "object" || typeof state.kind !== "string") return;
        const token = getToken();
        if (!token) return;
        const writer = resumeWriterRef.current;
        const key = JSON.stringify([token, String(fileId)]);
        if (writer.key !== key) {
            if (writer.timer !== null) window.clearTimeout(writer.timer);
            writer.key = key;
            writer.latest = null;
            writer.lastSent = "";
            writer.timer = null;
        }
        const serialized = JSON.stringify(state);
        if (serialized === JSON.stringify(writer.latest)) return;
        writer.latest = state;
        if (immediate) {
            flushResumeState();
            return;
        }
        if (writer.timer !== null) window.clearTimeout(writer.timer);
        writer.timer = window.setTimeout(flushResumeState, 1200);
    }, [active, fileId, flushResumeState, publicToken, resumeLookup?.available, resumeLookup?.fileId]);

    useEffect(() => {
        const onHidden = () => {
            if (document.visibilityState === "hidden") flushResumeState();
        };
        window.addEventListener("pagehide", flushResumeState);
        document.addEventListener("visibilitychange", onHidden);
        return () => {
            flushResumeState();
            window.removeEventListener("pagehide", flushResumeState);
            document.removeEventListener("visibilitychange", onHidden);
            const writer = resumeWriterRef.current;
            if (writer.timer !== null) {
                window.clearTimeout(writer.timer);
                writer.timer = null;
            }
        };
    }, [flushResumeState]);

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
    const description = previewMetadata?.description ?? null;
    const loadingHint = previewLoadingHint(kind, description);
    const canOpenWith = typeof window.AndroidTransfers?.openExternalFile === "function" && Boolean(publicFile || privateFile);
    const openWith = async () => {
        if (!canOpenWith || openWithPending) return;
        setOpenWithPending(true);
        try { await openFileWith({fileId, publicToken, name, mime: publicFile?.type || privateFile?.type || ""}); }
        catch (error) { window.alert(error.message || "Could not open file"); }
        finally { setOpenWithPending(false); }
    };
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
                if (cancelled || getToken() !== sessionToken) return;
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
                if (!cancelled) setPublicFile({...data, routeToken: publicToken});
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

            navigateToFolder();
        };

        window.addEventListener("keydown", handleKeyDown);
        return () => window.removeEventListener("keydown", handleKeyDown);
    }, [active, navigateToFolder]);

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

    useEffect(() => () => {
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

    return (<div data-no-pull-refresh="true" className={`absolute inset-0 z-10 flex h-screen flex-col ${kind === "video" && typeof window.AndroidTransfers?.openNativeVideo === "function" ? "bg-transparent" : "bg-[#0b0f0c]"} text-[#f3f7f4]`}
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
                      aria-hidden="true">{kind === "pdf" ? "picture_as_pdf" : kind === "docx" ? "description" : kind === "pptx" ? "slideshow" : kind === "image" ? "image" : kind === "text" ? "code" : kind === "markdown" ? "article" : kind === "audio" ? "audio_file" : "movie"}</span>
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
                    title={shareError || (kind === "video" ? "Copy public link for browsers and VLC" : "Copy a short public view link")} aria-live="polite"
                    className="flex shrink-0 items-center gap-1.5 rounded-md border border-[#2e8058] bg-[#17643d] px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#1d794a] disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#3ecf8e]">
                    <span className="material-symbols-outlined text-[17px]" aria-hidden="true">{sharePending ? "progress_activity" : shareStatus === "Copied!" ? "check" : "share"}</span>
                    {sharePending ? "Sharing…" : shareStatus || "Share"}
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

            <div className={`relative shrink-0 ${canOpenWith ? "" : "lg:hidden"}`} ref={mobileActionsRef}>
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
                    {canOpenWith && <button role="menuitem" type="button" disabled={openWithPending} onClick={() => { setMobileActionsOpen(false); void openWith(); }} className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left text-sm text-[#e7eee9] hover:bg-white/5 disabled:opacity-45"><span className="material-symbols-outlined text-[18px]">open_in_new</span>{openWithPending ? "Preparing…" : "Open with"}</button>}
                    {((fileId && !publicToken) || (publicToken && location.pathname.startsWith("/s/"))) && <button
                        role="menuitem" type="button" onClick={() => { setMobileActionsOpen(false); void copyShareLink(); }}
                        disabled={sharePending || (Boolean(fileId && !publicToken) && (privateFilePending || !privateFile))}
                        className="flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left text-sm text-[#e7eee9] hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-45">
                        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">share</span>
                        {sharePending ? "Sharing…" : shareStatus || "Share / Copy link"}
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
                    {loadingHint && <span className="tabular-nums text-xs text-[#c5d0c8]">{loadingHint}</span>}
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
                    {loadingHint && <span className="tabular-nums text-xs text-[#c5d0c8]">{loadingHint}</span>}
                </div>
            ) : publicToken && publicFileError ? (
                <div className="flex h-full flex-col items-center justify-center gap-2 px-6 text-center">
                    <span className="material-symbols-outlined text-[40px] text-[#ff6369]" aria-hidden="true">error</span>
                    <p className="text-sm text-[#ff6369]">{publicFileError}</p>
                </div>
            ) : fileId && !publicToken && resumeLookup?.fileId !== fileId ? (
                <div className="flex h-full flex-col items-center justify-center gap-3 text-sm text-[#898989]">
                    <span className="material-symbols-outlined animate-spin text-[32px]" aria-hidden="true">progress_activity</span>
                    Restoring your last position…
                    {loadingHint && <span className="tabular-nums text-xs text-[#c5d0c8]">{loadingHint}</span>}
                </div>
            ) : kind === "docx" || kind === "pptx" ? <Suspense fallback={<div className="p-6">Loading document viewer…</div>}><OfficeDocumentViewer fileId={fileId} publicToken={publicToken} kind={kind} fileName={name} resumeState={resumeLookup?.resumeState} onResumeStateChange={saveResumeState}/></Suspense> : kind === "text" || kind === "markdown" ? <FileContentPreview fileId={fileId} fileName={publicFile?.name || privateFile?.name || name} kind={kind} navigate={navigate} publicToken={publicToken} onRegisterActions={registerPreviewActions} resumeState={resumeLookup?.resumeState} onResumeStateChange={saveResumeState}/> : kind === "image" ? <MediaPreview fileId={fileId} navigate={navigate} type="image" fileName={name} publicToken={publicToken} active={active} resumeState={resumeLookup?.resumeState} onResumeStateChange={saveResumeState}/> : kind === "pdf" ?
                <MediaPreview key={publicToken ? "public:"+publicToken : "private:"+fileId} fileId={fileId} navigate={navigate} type="pdf" fileName={name} description={description} publicToken={publicToken} active={active} resumeState={resumeLookup?.resumeState} onResumeStateChange={saveResumeState}/> : kind === "audio" ?
                    <MediaPreview key={publicToken ? "public:"+publicToken : "private:"+fileId} fileId={fileId} navigate={navigate} type="audio" fileName={name} description={description} publicToken={publicToken} active={active} resumeAt={resumeLookup?.position || 0} activityFileId={!publicToken && resumeLookup?.available ? fileId : null}/> : kind !== "video" ? (
                        <div className="flex h-full flex-col items-center justify-center gap-2 text-center text-[#898989]">
                            <span className="material-symbols-outlined text-[40px] text-[#4d4d4d]" aria-hidden="true">visibility_off</span>
                            <p className="text-sm text-[#fafafa]">Preview isn't available for this file type yet.</p>
                        </div>) : error ? (<div className="flex h-full flex-col items-center justify-center gap-2 text-center">
                        <span className="material-symbols-outlined text-[40px] text-[#ff6369]" aria-hidden="true">error</span>
                        <p className="text-sm text-[#ff6369]">{error}</p>
                    </div>) : !publicToken && fileId && resumeLookup?.fileId !== fileId ? (<div className="flex h-full flex-col items-center justify-center gap-3 text-sm text-[#898989]">
                        <span className="material-symbols-outlined animate-spin text-[32px]" aria-hidden="true">progress_activity</span>
                        Restoring playback position…
                    {loadingHint && <span className="tabular-nums text-xs text-[#c5d0c8]">{loadingHint}</span>}
                    </div>) : !source ? (<div className="flex h-full flex-col items-center justify-center gap-3 text-sm text-[#898989]">
                        <span className="material-symbols-outlined animate-spin text-[32px]" aria-hidden="true">progress_activity</span>
                        {status}
                        {loadingHint && <span className="tabular-nums text-xs text-[#c5d0c8]">{loadingHint}</span>}
                    </div>) : (<div className="flex h-full w-full min-h-0 flex-col">
                        {!publicToken && resumeLookup?.available === false && <p role="status" className="shrink-0 px-3 py-1 text-xs text-[#eec666]">Saved playback position unavailable. Playback history will not be updated in this session.</p>}
                        <div className="min-h-0 min-w-0 flex-1">
                            <VideoPlayer
                                key={source.streamUrl}
                                file={{name, description}}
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
