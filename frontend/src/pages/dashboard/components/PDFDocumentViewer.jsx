import {storedPageCount} from "./previewMetadata.js";
import {useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState} from "react";
import {PreviewMessage} from "./previewShared.jsx";
import {pdfLayout, pageSize, readPdfPageSize, pdfPageOffsets, pdfPageAt, pdfVisiblePageRange} from "./pdfLayout.js";
import {fetchPdfRange, openPdfRangeTransport, PDF_RANGE_SIZE} from "./pdfRangeTransport.js";
import {createPdfPrefetch} from "./pdfPrefetch.js";

/**
 * Render PDFs with PDF.js so the viewer controls and page rendering stay inside StoreLimitless.
 * The document is loaded through the existing signed URL and supports the backend's byte ranges.
 * @param {{streamUrl: string, fileName?: string}} props
 */
/**
 * Render an individual PDF page only while it is near the scroll viewport.
 * Page placeholders keep the document's continuous vertical layout stable,
 * while releasing canvases outside the viewport to limit memory use.
 */
function PDFPageCanvas({documentProxy, pageNumber, size, top, scrollRoot, onError, onPageSize, prefetch}) {
    const wrapperRef = useRef(null);
    const canvasRef = useRef(null);
    const [nearViewport, setNearViewport] = useState(false);
    // Unknown page heights use the first page aspect ratio until inspected.
    const {width: pageWidth, height: pageHeight} = size;

    useEffect(() => {
        const element = wrapperRef.current;
        if (!element) return undefined;

        if (typeof IntersectionObserver === "undefined") {
            setNearViewport(true);
            return undefined;
        }

        const observer = new IntersectionObserver((entries) => {
            for (const entry of entries) {
                if (entry.target === element) setNearViewport(entry.isIntersecting);
            }
        }, {
            root: scrollRoot || null,
            rootMargin: "250px 0px",
            threshold: 0,
        });

        observer.observe(element);
        return () => observer.disconnect();
    }, [scrollRoot]);

    useEffect(() => {
        if (!nearViewport || !documentProxy) return undefined;

        let cancelled = false;
        let renderTask = null;
        const finishForeground = prefetch?.beginForeground(pageNumber) || (() => {});
        const canvas = canvasRef.current;

        const timer = window.setTimeout(async () => {
            try {
                const page = await documentProxy.getPage(pageNumber);
                if (cancelled) return;

                const actual = pageSize(page);
                onPageSize(pageNumber, actual);
                const viewport = page.getViewport({scale: pageWidth / actual.width});
                const context = canvas?.getContext("2d", {alpha: false});

                if (!canvas || !context) {
                    throw new Error("Your browser could not create a PDF rendering surface.");
                }

                // Cap backing bitmap memory even for unusually large PDFs and mobile zoom.
                const isTouchDisplay = window.matchMedia?.("(pointer: coarse)").matches || window.innerWidth < 768;
                const outputScale = Math.min(window.devicePixelRatio || 1, isTouchDisplay ? 1.5 : 2,
                    Math.sqrt(3000000 / Math.max(1, viewport.width * viewport.height)),
                    4096 / Math.max(1, viewport.width, viewport.height));
                canvas.width = Math.max(1, Math.floor(viewport.width * outputScale));
                canvas.height = Math.max(1, Math.floor(viewport.height * outputScale));


                renderTask = page.render({
                    canvasContext: context,
                    viewport,
                    transform: outputScale !== 1
                        ? [outputScale, 0, 0, outputScale, 0, 0]
                        : null,
                });
                await renderTask.promise;
                if (!cancelled) finishForeground(true);
            } catch (error) {
                if (!cancelled) finishForeground(false);
                if (!cancelled && (!error || error.name !== "RenderingCancelledException")) {
                    onError((error && error.message) || "Could not render this PDF page.");
                }
            }
        }, 0);

        return () => {
            cancelled = true;
            window.clearTimeout(timer);
            finishForeground(false, true);
            if (renderTask) {
                try {
                    renderTask.cancel();
                    void renderTask.promise.catch(() => {});
                } catch {
                    // A finished render task does not need further cancellation.
                }
            }
            // Keep the last bitmap during zoom; CSS stretches it until a sharper render is ready.
        };
    }, [documentProxy, pageNumber, pageWidth, nearViewport, onError, onPageSize, prefetch]);

    useEffect(() => {
        const canvas = canvasRef.current;
        return () => {
            if (canvas) {
                canvas.width = 0;
                canvas.height = 0;
            }
        };
    }, [nearViewport]);

    return <div
        ref={wrapperRef}
        data-pdf-page={pageNumber}
        className="absolute left-0 right-0 mx-auto flex shrink-0 justify-center bg-white shadow-[0_8px_32px_rgba(0,0,0,0.24)]"
        style={{
            top: `${top}px`,
            width: `${pageWidth}px`,
            height: `${pageHeight}px`,
        }}
    >
        <canvas
            ref={canvasRef}
            role="img"
            aria-label={`PDF page ${pageNumber}`}
            className="block h-full w-full bg-white"
        />
    </div>;
}

export function PDFDocumentViewer({streamUrl, fileName, description, resumeState, onResumeStateChange}) {
    const [documentProxy, setDocumentProxy] = useState(null);
    const [prefetch, setPrefetch] = useState(null);
    const [prefetchProgress, setPrefetchProgress] = useState(null);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState("");
    const [pageError, setPageError] = useState("");
    const [pageSizes, setPageSizes] = useState([]);
    const pageCount = pageSizes.length;
    const displayedPageCount = pageCount || storedPageCount(description);
    const [pageNumber, setPageNumber] = useState(1);
    const [visibleRange, setVisibleRange] = useState({first: 0, last: 5});
    const displayedPageNumber = pageCount ? pageNumber : 0;
    const [pageInput, setPageInput] = useState("1");
    const [zoom, setZoom] = useState(1);
    const [fitToWidth, setFitToWidth] = useState(true);
    const [containerWidth, setContainerWidth] = useState(0);
    const [containerHeight, setContainerHeight] = useState(0);
    const layout = useMemo(() => pdfLayout(pageSizes, containerWidth, fitToWidth ? 1 : zoom), [pageSizes, containerWidth, fitToWidth, zoom]);
    const pageGeometry = useMemo(() => layout ? pdfPageOffsets(layout.pages) : {offsets: [], height: 0}, [layout]);
    const containerRef = useRef(null);
    const pinchRef = useRef(null);
    const anchorRef = useRef(null);
    const zoomFrameRef = useRef(null);
    const zoomStateRef = useRef({zoom, fitToWidth, containerWidth});
    zoomStateRef.current = {zoom, fitToWidth, containerWidth, pageNumber};
    const scrollFrameRef = useRef(null);
    const previousLayoutRef = useRef(null);
    const resumeAppliedRef = useRef(false);
    const recordPageSize = useCallback((number, size) => {
        setPageSizes(current => {
            const index = number - 1;
            if (index < 0 || index >= current.length) return current;
            if (current[index]?.width === size.width && current[index]?.height === size.height) return current;
            const next = current.slice();
            next[index] = size;
            return next;
        });
    }, []);

    useEffect(() => {
        let cancelled = false;
        let loadingTask = null;
        let pageQueue = null;
        const controller = new AbortController();
        previousLayoutRef.current = null;
        resumeAppliedRef.current = false;
        setDocumentProxy(null);
        setPrefetch(null);
        setPrefetchProgress(null);
        setLoading(true);
        setLoadError("");
        setPageError("");
        setPageSizes([]);
        setPageNumber(1);
        setVisibleRange({first: 0, last: 5});
        setPageInput("1");

        if (!streamUrl) return () => controller.abort();

        (async () => {
            try {
                // PDF.js is intentionally loaded only when a PDF is opened. Browsing
                // folders and opening other file types no longer downloads its parser.
                // Module startup and the first 256 KiB stream range are independent.
                // Fetch them together so a cold PDF open does not pay both latencies in sequence.
                const [pdfjsLib, workerModule, initialRange] = await Promise.all([
                    import("pdfjs-dist/build/pdf.mjs"),
                    import("pdfjs-dist/build/pdf.worker.mjs?url"),
                    fetchPdfRange(streamUrl, 0, PDF_RANGE_SIZE, controller.signal),
                ]);

                if (cancelled) return;

                pdfjsLib.GlobalWorkerOptions.workerSrc = workerModule.default;
                const transport = await openPdfRangeTransport(pdfjsLib, streamUrl, controller, error => {
                    if (cancelled) return;
                    pageQueue?.close();
                    setLoadError(error.message || "Could not stream PDF data");
                    setLoading(false);
                    if (loadingTask) void loadingTask.destroy().catch(() => {});
                }, initialRange);
                if (cancelled) return;
                loadingTask = pdfjsLib.getDocument({
                    range: transport,
                    rangeChunkSize: PDF_RANGE_SIZE,
                    disableAutoFetch: true,
                    disableStream: true,
                });

                const loadedDocument = await loadingTask.promise;
                if (cancelled) return;
                const firstSize = await readPdfPageSize(loadedDocument, 1);
                if (cancelled || controller.signal.aborted) return;
                const sizes = new Array(loadedDocument.numPages).fill(null);
                sizes[0] = firstSize;
                pageQueue = createPdfPrefetch(loadedDocument, {
                    onPageSize: (number, page) => recordPageSize(number, pageSize(page)),
                    onProgress: setPrefetchProgress,
                });
                setPageSizes(sizes);
                setPrefetch(pageQueue);
                setDocumentProxy(loadedDocument);
                setLoading(false);
            } catch (error) {
                if (cancelled || controller.signal.aborted) return;
                const message = error && error.name === "PasswordException"
                    ? "This PDF is password-protected and cannot be opened without its password."
                    : (error && error.message) || "The PDF may be damaged or use an unsupported feature.";
                setLoadError(message);
                setLoading(false);
            }
        })();

        return () => {
            cancelled = true;
            pageQueue?.close();
            controller.abort();
            // One owner destroys the loading task, including its document and worker.
            // Handle rejection during rapid close/reopen rather than leaking it globally.
            if (loadingTask) void Promise.resolve().then(() => loadingTask.destroy()).catch(error => {
                console.debug("PDF cleanup:", error);
            });
        };
    }, [streamUrl, recordPageSize]);

    useEffect(() => {
        prefetch?.setPriority(pageNumber);
    }, [prefetch, pageNumber]);

    useEffect(() => {
        const container = containerRef.current;
        if (!container) return undefined;

        const updateWidth = () => {
            const style = window.getComputedStyle(container);
            const padding = (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
            setContainerWidth(Math.max(0, Math.floor(container.clientWidth - padding)));
            setContainerHeight(container.clientHeight);
        };
        updateWidth();

        if (typeof ResizeObserver !== "undefined") {
            const observer = new ResizeObserver(updateWidth);
            observer.observe(container);
            return () => observer.disconnect();
        }

        window.addEventListener("resize", updateWidth);
        return () => window.removeEventListener("resize", updateWidth);
    }, []);

    useEffect(() => {
        setPageInput(String(pageNumber));
    }, [pageNumber]);

    useEffect(() => () => {
        if (scrollFrameRef.current !== null) {
            window.cancelAnimationFrame(scrollFrameRef.current);
        }
    }, []);

    const updateCurrentPage = useCallback(() => {
        const container = containerRef.current;
        if (!container || !layout || !pageCount) return;

        const markerOffset = Math.min(180, container.clientHeight * 0.35);
        const paddingTop = parseFloat(window.getComputedStyle(container).paddingTop) || 0;
        const markerPosition = container.scrollTop + markerOffset - paddingTop;
        const selectedIndex = pdfPageAt(layout.pages, pageGeometry.offsets, markerPosition);
        const selectedPage = selectedIndex + 1;
        setPageNumber(current => current === selectedPage ? current : selectedPage);

        const nextRange = pdfVisiblePageRange(
            layout.pages, pageGeometry.offsets,
            container.scrollTop, container.clientHeight, paddingTop,
        );
        setVisibleRange(current => current.first === nextRange.first && current.last === nextRange.last ? current : nextRange);

        if (resumeAppliedRef.current && onResumeStateChange) {
            const selectedHeight = Math.max(1, layout.pages[selectedIndex].height);
            const offset = Math.max(0, Math.min(1,
                (markerPosition - pageGeometry.offsets[selectedIndex]) / selectedHeight,
            ));
            onResumeStateChange({
                kind: "pdf",
                page: selectedPage,
                page_count: pageCount,
                offset,
                zoom: fitToWidth ? 1 : zoom,
                fit_width: fitToWidth,
            });
        }
    }, [fitToWidth, layout, onResumeStateChange, pageCount, pageGeometry, zoom]);

    const handleViewerScroll = useCallback(() => {
        if (scrollFrameRef.current !== null) {
            window.cancelAnimationFrame(scrollFrameRef.current);
        }
        scrollFrameRef.current = window.requestAnimationFrame(() => {
            scrollFrameRef.current = null;
            updateCurrentPage();
        });
    }, [updateCurrentPage]);

    useLayoutEffect(() => {
        const container = containerRef.current;
        if (!container || !documentProxy || !layout || !pageCount || resumeAppliedRef.current) return;
        const state = resumeState?.kind === "pdf" ? resumeState : null;
        const desiredFit = typeof state?.fit_width === "boolean" ? state.fit_width : true;
        const desiredZoom = desiredFit ? 1 : Math.max(0.25, Math.min(3, Number(state?.zoom) || 1));
        if (fitToWidth !== desiredFit || Math.abs(zoom - desiredZoom) > 0.001) {
            setFitToWidth(desiredFit);
            setZoom(desiredZoom);
            return;
        }

        const page = Math.max(1, Math.min(pageCount, Math.trunc(Number(state?.page) || 1)));
        const pageIndex = page - 1;
        const offset = Math.max(0, Math.min(1, Number(state?.offset) || 0));
        const paddingTop = parseFloat(window.getComputedStyle(container).paddingTop) || 0;
        const markerOffset = Math.min(180, container.clientHeight * 0.35);
        container.scrollTop = Math.max(0,
            paddingTop + pageGeometry.offsets[pageIndex] + offset * layout.pages[pageIndex].height - markerOffset,
        );
        prefetch?.setPriority(page);
        setPageNumber(page);
        setPageInput(String(page));
        setVisibleRange(pdfVisiblePageRange(
            layout.pages, pageGeometry.offsets,
            container.scrollTop, container.clientHeight, paddingTop,
        ));
        resumeAppliedRef.current = true;
    }, [documentProxy, fitToWidth, layout, pageCount, pageGeometry, prefetch, resumeState, zoom]);

    useEffect(() => {
        if (resumeAppliedRef.current) updateCurrentPage();
    }, [containerHeight, fitToWidth, updateCurrentPage, zoom]);

    const goToPage = useCallback((value) => {
        const parsed = Number.parseInt(String(value), 10);
        if (!Number.isFinite(parsed) || pageCount < 1) {
            setPageInput(String(pageNumber));
            return;
        }

        const nextPage = Math.max(1, Math.min(pageCount, parsed));
        const container = containerRef.current;
        if (container && layout) {
            const paddingTop = parseFloat(window.getComputedStyle(container).paddingTop) || 0;
            container.scrollTop = Math.max(0, pageGeometry.offsets[nextPage - 1]);
            const nextRange = pdfVisiblePageRange(
                layout.pages, pageGeometry.offsets,
                container.scrollTop, container.clientHeight, paddingTop,
            );
            setVisibleRange(nextRange);
        }
        prefetch?.setPriority(nextPage);
        setPageNumber(nextPage);
        setPageInput(String(nextPage));
    }, [layout, pageCount, pageGeometry, pageNumber, prefetch]);


    // Native one-finger scrolling remains available; only a two-finger
    // gesture is consumed. Track the point under the midpoint across layout.
    useLayoutEffect(() => {
        const anchor = anchorRef.current;
        const container = containerRef.current;
        if (!container) return;
        const previous = previousLayoutRef.current;
        previousLayoutRef.current = layout;
        if (!anchor && previous && layout && previous.width === layout.width && previous.pages.length === layout.pages.length) {
            // Correct the scroll offset when a previously unseen page above the viewport gets its actual height.
            const currentIndex = Math.max(0, zoomStateRef.current.pageNumber - 1);
            let delta = 0;
            for (let i = 0; i < currentIndex; i++) delta += layout.pages[i].height - previous.pages[i].height;
            if (delta) container.scrollTop += delta;
        }
        const page = anchor && container.querySelector(`[data-pdf-page="${anchor.page}"]`);
        if (page) {
            const rect = page.getBoundingClientRect();
            const viewport = container.getBoundingClientRect();
            container.scrollLeft += rect.left + rect.width * anchor.x - viewport.left - anchor.localX;
            container.scrollTop += rect.top + rect.height * anchor.y - viewport.top - anchor.localY;
        }
        if (fitToWidth || zoom <= 1) container.scrollLeft = 0;
        else container.scrollLeft = Math.max(0, Math.min(container.scrollLeft, container.scrollWidth - container.clientWidth));
        anchorRef.current = null;
    }, [zoom, fitToWidth, layout]);

    useEffect(() => {
        const container = containerRef.current;
        if (!container) return undefined;
        const geometry = touches => ({
            distance: Math.max(1, Math.hypot(touches[0].clientX - touches[1].clientX, touches[0].clientY - touches[1].clientY)),
            x: (touches[0].clientX + touches[1].clientX) / 2,
            y: (touches[0].clientY + touches[1].clientY) / 2,
        });
        const start = event => {
            if (event.touches.length !== 2) return;
            const point = geometry(event.touches);
            const pages = Array.from(container.querySelectorAll("[data-pdf-page]"));
            const page = pages.find(node => {
                const rect = node.getBoundingClientRect();
                return point.y >= rect.top && point.y <= rect.bottom;
            }) || pages.find(node => node.dataset.pdfPage === String(zoomStateRef.current.pageNumber)) || pages[0];
            if (!page) return;
            const rect = page.getBoundingClientRect();
            const state = zoomStateRef.current;
            const initialZoom = state.fitToWidth ? 1 : state.zoom;
            pinchRef.current = {distance: point.distance, zoom: initialZoom, page: page.dataset.pdfPage,
                x: Math.max(0, Math.min(1, (point.x - rect.left) / rect.width)),
                y: Math.max(0, Math.min(1, (point.y - rect.top) / rect.height))};
            if (event.cancelable) event.preventDefault();
        };
        const move = event => {
            if (event.touches.length !== 2) return;
            if (!pinchRef.current) start(event);
            const pinch = pinchRef.current;
            if (!pinch) return;
            if (event.cancelable) event.preventDefault();
            const point = geometry(event.touches);
            if (zoomFrameRef.current !== null) window.cancelAnimationFrame(zoomFrameRef.current);
            zoomFrameRef.current = window.requestAnimationFrame(() => {
                zoomFrameRef.current = null;
                const rect = container.getBoundingClientRect();
                const nextZoom = Math.min(3, Math.max(0.25, pinch.zoom * point.distance / pinch.distance));
                const anchor = {...pinch, localX: point.x - rect.left, localY: point.y - rect.top};
                if (!zoomStateRef.current.fitToWidth && nextZoom === zoomStateRef.current.zoom) {
                    // At the zoom limit, a moving midpoint still pans the page.
                    const page = container.querySelector(`[data-pdf-page="${anchor.page}"]`);
                    if (page) {
                        const bounds = page.getBoundingClientRect();
                        container.scrollLeft += bounds.left + bounds.width * anchor.x - rect.left - anchor.localX;
                        container.scrollTop += bounds.top + bounds.height * anchor.y - rect.top - anchor.localY;
                    }
                    return;
                }
                anchorRef.current = anchor;
                setFitToWidth(false);
                setZoom(nextZoom);
            });
        };
        const end = event => {
            if (event.touches.length < 2) pinchRef.current = null;
        };
        container.addEventListener("touchstart", start, {passive: false});
        container.addEventListener("touchmove", move, {passive: false});
        container.addEventListener("touchend", end);
        container.addEventListener("touchcancel", end);
        return () => {
            container.removeEventListener("touchstart", start);
            container.removeEventListener("touchmove", move);
            container.removeEventListener("touchend", end);
            container.removeEventListener("touchcancel", end);
            if (zoomFrameRef.current !== null) window.cancelAnimationFrame(zoomFrameRef.current);
            zoomFrameRef.current = null;
            pinchRef.current = null;
            anchorRef.current = null;
        };
    }, []);

    const changeZoom = useCallback((amount) => {
        const state = zoomStateRef.current;
        const current = state.fitToWidth ? 1 : state.zoom;
        setFitToWidth(false);
        setZoom(Math.max(0.25, Math.min(3, Math.round((current + amount) * 100) / 100)));
    }, []);

    const handlePageError = useCallback((message) => {
        setPageError(message);
    }, []);

    const buttonClass = "inline-flex h-8 min-w-8 items-center justify-center gap-1 rounded-md border border-[#3a493f] px-2 text-xs text-[#e7eee9] transition-colors hover:border-[#3ecf8e]/50 hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-35 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#3ecf8e]";
    const iconButtonClass = "inline-flex h-8 w-8 items-center justify-center rounded-md border border-[#3a493f] text-[#e7eee9] transition-colors hover:border-[#3ecf8e]/50 hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-35 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#3ecf8e]";

    return <div className="flex h-full min-h-0 w-full flex-col bg-[#111111]">
        <div className="z-10 flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[#2e3a32] bg-[#171d19] px-3 py-2">
            <div className="flex min-w-0 items-center gap-1.5">
                <button type="button" className={iconButtonClass} onClick={() => goToPage(pageNumber - 1)}
                        disabled={loading || pageNumber <= 1} aria-label="Previous page" title="Previous page">
                    <span className="material-symbols-outlined text-[19px]" aria-hidden="true">chevron_left</span>
                </button>
                <input
                    type="number"
                    min={pageCount ? 1 : 0}
                    max={displayedPageCount || 1}
                    value={pageCount ? pageInput : "0"}
                    onChange={(event) => setPageInput(event.target.value)}
                    onBlur={() => goToPage(pageInput)}
                    onKeyDown={(event) => {
                        if (event.key === "Enter") {
                            goToPage(pageInput);
                            event.currentTarget.blur();
                        }
                    }}
                    disabled={loading || Boolean(loadError)}
                    aria-label="Current PDF page"
                    className="h-8 w-14 rounded-md border border-[#3a493f] bg-[#101410] px-1 text-center text-xs tabular-nums text-white outline-none focus:border-[#3ecf8e]"
                />
                <span className="whitespace-nowrap text-xs text-[#9aa79e]">of {displayedPageCount || "—"}</span>
                <button type="button" className={iconButtonClass} onClick={() => goToPage(pageNumber + 1)}
                        disabled={loading || pageNumber >= pageCount} aria-label="Next page" title="Next page">
                    <span className="material-symbols-outlined text-[19px]" aria-hidden="true">chevron_right</span>
                </button>
            </div>

            <div className="flex items-center gap-1.5">
                <button type="button" className={iconButtonClass} onClick={() => changeZoom(-0.15)}
                        disabled={loading || Boolean(loadError) || (!fitToWidth && zoom <= 0.25)} aria-label="Zoom out" title="Zoom out">
                    <span className="material-symbols-outlined text-[18px]" aria-hidden="true">remove</span>
                </button>
                <span className="min-w-12 text-center text-xs tabular-nums text-[#c5d0c8]">
                    {fitToWidth ? "Fit width" : Math.round(zoom * 100) + "%"}
                </span>
                <button type="button" className={iconButtonClass} onClick={() => changeZoom(0.15)}
                        disabled={loading || Boolean(loadError) || (!fitToWidth && zoom >= 3)} aria-label="Zoom in" title="Zoom in">
                    <span className="material-symbols-outlined text-[18px]" aria-hidden="true">add</span>
                </button>
                <button type="button" className={buttonClass} onClick={() => { setZoom(1); setFitToWidth(true); }}
                        disabled={loading || Boolean(loadError) || fitToWidth} title="Fit page to viewer width">
                    <span className="material-symbols-outlined text-[16px]" aria-hidden="true">fit_screen</span>
                    <span className="hidden sm:inline">Fit width</span>
                </button>
            </div>
        </div>

        <div
            ref={containerRef}
            data-no-pull-refresh="true"
            style={{touchAction: "pan-x pan-y", overscrollBehavior: "contain", overflowAnchor: "none", scrollBehavior: "auto", overflowX: fitToWidth || zoom <= 1 ? "hidden" : "auto"}}
            onScroll={handleViewerScroll}
            className="relative min-h-0 min-w-0 w-full flex-1 overflow-y-auto bg-[#0d100e] px-3 py-4 sm:px-6 sm:py-6"
        >
            {loading && <PreviewMessage message="Loading PDF…"/>}
            {!loading && loadError && <PreviewMessage message={loadError}/>}
            {!loading && !loadError && documentProxy && layout && (
                <div
                    className="relative"
                    style={{width: layout.width, height: pageGeometry.height}}
                >
                    {Array.from({
                        length: Math.max(0, Math.min(pageCount, visibleRange.last) - Math.min(pageCount, visibleRange.first)),
                    }, (_, offset) => {
                        const index = Math.min(pageCount, visibleRange.first) + offset;
                        return <PDFPageCanvas
                            key={index + 1}
                            documentProxy={documentProxy}
                            pageNumber={index + 1}
                            size={layout.pages[index]}
                            top={pageGeometry.offsets[index]}
                            onPageSize={recordPageSize}
                            prefetch={prefetch}
                            scrollRoot={containerRef.current}
                            onError={handlePageError}
                        />;
                    })}
                </div>
            )}
            {pageError && <div role="alert" className="sticky bottom-3 mx-auto mt-3 max-w-xl rounded-lg border border-[#784448] bg-[#301d20] px-4 py-3 text-sm text-[#ffb8bc]">{pageError}</div>}
        </div>
        <div className="flex shrink-0 items-center justify-between gap-2 border-t border-[#2e3a32] bg-[#171d19] px-3 py-1.5 text-[11px] text-[#849188]">
            <span className="min-w-0 truncate" title={fileName}>{fileName || "PDF document"}</span>
            <div className="flex shrink-0 items-center gap-2">
                {prefetchProgress && <span title="Nearby PDF pages prepared">{prefetchProgress.state === "ready" ? "Nearby pages ready" : `${prefetchProgress.ready}/${prefetchProgress.total} pages ready`}</span>}
                <span>{displayedPageCount ? `Page ${displayedPageNumber} of ${displayedPageCount}` : "PDF viewer"}</span>
            </div>
        </div>
    </div>;
}

