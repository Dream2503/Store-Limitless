import {useModalBack} from "../useModalBack.js";
import {useCallback, useEffect, useMemo, useRef, useState} from "react";
import {Link, useNavigate, useParams, useSearchParams} from "react-router-dom";
import {API_URL, publicShareUrl} from "../api.js";
import {ThemeToggle} from "../ThemeContext.jsx";
import {formatDate, formatFileSize, getFileIcon} from "./dashboard/utils.js";

function parentFolderPath(path) {
    const parts = String(path || "").split("/").filter(Boolean);
    return parts.slice(0, -1).join("/");
}

function formatTimestamp(value) {
    if (!value) return "Unknown";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "Unknown" : date.toLocaleString();
}

function publicFileDownloadUrl(shareId) {
    return API_URL + "/public/download/" + encodeURIComponent(String(shareId || ""));
}

function publicFolderZipUrl(shareId, name) {
    const params = new URLSearchParams({filename: (name || "shared-folder") + ".zip"});
    return API_URL + "/public/download-zip/folder/" + encodeURIComponent(String(shareId || "")) + "?" + params.toString();
}

function PublicItemDetailsModal({item, rootName, onClose}) {
    const isFolder = item?.type === "folder";
    const object = item?.object || {};
    const extension = item?.name?.includes(".") ? item.name.split(".").pop().toUpperCase() : "";
    const type = isFolder ? "Folder" : (object.type || extension || "File");
    const folderParentPath = isFolder ? parentFolderPath(item.path) : "";
    const location = isFolder
        ? (folderParentPath ? rootName + "/" + folderParentPath : rootName)
        : (item.folder_path ? rootName + "/" + item.folder_path : rootName);
    const rows = [
        {label: "Type", value: type},
        {label: isFolder ? "Total size" : "Size", value: formatFileSize(isFolder ? object.total_size_bytes : object.size)},
        {label: "Location", value: location},
        ...(isFolder && item.path ? [{label: "Folder path", value: rootName + "/" + item.path}] : []),
        ...(object.modified_at ? [{label: "Last modified", value: new Date(object.modified_at).toLocaleString()}] : []),
        {label: "Access", value: "Public · Read only"},
    ];

    useEffect(() => {
        const handleKeyDown = (event) => {
            if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                onClose();
            }
        };
        window.addEventListener("keydown", handleKeyDown);
        return () => window.removeEventListener("keydown", handleKeyDown);
    }, [onClose]);

    return (
        <div className="fixed inset-0 z-[260] flex items-center justify-center bg-black/65 px-4 py-6 backdrop-blur-sm" onMouseDown={(event) => {
            if (event.target === event.currentTarget) onClose();
        }}>
            <section role="dialog" aria-modal="true" aria-labelledby="public-item-details-title"
                     className="w-full max-w-md overflow-hidden rounded-xl border border-[#363636] bg-[#1c1c1c] shadow-2xl">
                <header className="flex items-start gap-3 border-b border-[#303030] px-5 py-4">
                    <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[#3ecf8e]/20 bg-[#3ecf8e]/10">
                        <span className="material-symbols-outlined text-[22px] text-[#3ecf8e]" aria-hidden="true">{isFolder ? "folder" : getFileIcon(item?.name).icon}</span>
                    </div>
                    <div className="min-w-0 flex-1">
                        <h2 id="public-item-details-title" className="text-base font-medium text-[#fafafa]">Details</h2>
                        <p className="mt-1 break-words text-sm text-[#a3a3a3]">{item?.name || "Untitled"}</p>
                    </div>
                    <button type="button" onClick={onClose} aria-label="Close details"
                            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-[#898989] transition-colors hover:bg-white/[0.06] hover:text-white">
                        <span className="material-symbols-outlined text-[19px]" aria-hidden="true">close</span>
                    </button>
                </header>
                <dl className="divide-y divide-[#2d2d2d] px-5">
                    {rows.map(({label, value}) => (
                        <div key={label} className="grid grid-cols-[112px_minmax(0,1fr)] gap-3 py-3 text-sm">
                            <dt className="text-[#898989]">{label}</dt>
                            <dd className="min-w-0 break-words text-right text-[#e5e5e5]">{value}</dd>
                        </div>
                    ))}
                </dl>
                <footer className="flex justify-end border-t border-[#303030] px-5 py-4">
                    <button type="button" onClick={onClose}
                            className="rounded-md border border-[#3a3a3a] px-4 py-2 text-sm text-[#e5e5e5] transition-colors hover:bg-white/[0.05] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#3ecf8e]">
                        Close
                    </button>
                </footer>
            </section>
        </div>
    );
}

/**
 * Public read-only folder browser.
 *
 * The manifest is fetched once for the shared root. Navigation changes only the
 * relative path in the URL; the banner and its statistics always describe the
 * original folder that the owner shared.
 */
export default function PublicFolder() {
    const {shareId = ""} = useParams();
    const navigate = useNavigate();
    const [searchParams, setSearchParams] = useSearchParams();
    const [manifest, setManifest] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [query, setQuery] = useState("");
    const [selectedItems, setSelectedItems] = useState(() => new Set());
    const selectedItemsRef = useRef(selectedItems);
    selectedItemsRef.current = selectedItems;
    const [marquee, setMarquee] = useState(null);
    const [detailsItem, setDetailsItem] = useState(null);
    const [contextMenu, setContextMenu] = useState(null);
    useModalBack(Boolean(detailsItem), () => setDetailsItem(null), 260);
    useModalBack(Boolean(contextMenu), () => setContextMenu(null), 280);
    const [copyStatus, setCopyStatus] = useState("");
    const [zipDownloading, setZipDownloading] = useState(false);
    const selectionSurfaceRef = useRef(null);
    const dragStateRef = useRef(null);
    const suppressClickRef = useRef(false);
    const selectionAnchorRef = useRef(null);
    const touchLongPressRef = useRef(null);

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setError("");
        setManifest(null);
        setSelectedItems(new Set());
        selectionAnchorRef.current = null;

        fetch(API_URL + "/public/folder/" + encodeURIComponent(shareId), {
            method: "GET",
            cache: "no-store",
            signal: controller.signal,
        }).then(async (response) => {
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(data.detail || "This public folder link is unavailable.");
            setManifest(data);
        }).catch((reason) => {
            if (reason.name !== "AbortError") {
                setError(reason instanceof Error ? reason.message : "Could not load this folder.");
            }
        }).finally(() => {
            if (!controller.signal.aborted) setLoading(false);
        });

        return () => controller.abort();
    }, [shareId]);

    const allFolders = useMemo(() => Array.isArray(manifest?.folders) ? manifest.folders : [], [manifest?.folders]);
    const allFiles = useMemo(() => Array.isArray(manifest?.files) ? manifest.files : [], [manifest?.files]);
    const rootFolderName = manifest?.folder?.name || "Shared folder";
    const requestedPath = searchParams.get("path") || "";

    const knownFolderPaths = useMemo(
        () => new Set(["", ...allFolders.map((folder) => String(folder.path || ""))]),
        [allFolders],
    );
    const currentPath = knownFolderPaths.has(requestedPath) ? requestedPath : "";
    const normalizedQuery = query.trim().toLocaleLowerCase();
    const isSearching = Boolean(normalizedQuery);

    const visibleFolders = useMemo(() => {
        const candidates = isSearching
            ? allFolders
            : allFolders.filter((folder) => parentFolderPath(folder.path) === currentPath);
        return candidates.filter((folder) =>
            !isSearching || (String(folder.name) + " " + String(folder.path)).toLocaleLowerCase().includes(normalizedQuery)
        ).slice().sort((a, b) => String(a.name).localeCompare(String(b.name), undefined, {sensitivity: "base"}));
    }, [allFolders, currentPath, isSearching, normalizedQuery]);

    const visibleFiles = useMemo(() => {
        const candidates = isSearching
            ? allFiles
            : allFiles.filter((file) => String(file.folder_path || "") === currentPath);
        return candidates.filter((file) =>
            !isSearching || (String(file.name) + " " + String(file.folder_path || "")).toLocaleLowerCase().includes(normalizedQuery)
        ).slice().sort((a, b) => String(a.name).localeCompare(String(b.name), undefined, {sensitivity: "base"}));
    }, [allFiles, currentPath, isSearching, normalizedQuery]);

    const totalBytes = useMemo(
        () => allFiles.reduce((total, file) => total + Math.max(0, Number(file.size) || 0), 0),
        [allFiles],
    );

    const folderSizes = useMemo(() => {
        const sizes = new Map();
        for (const folder of allFolders) {
            const path = String(folder.path || "");
            sizes.set(path, allFiles.reduce((total, file) => {
                const filePath = String(file.folder_path || "");
                return filePath === path || filePath.startsWith(path + "/")
                    ? total + Math.max(0, Number(file.size) || 0)
                    : total;
            }, 0));
        }
        return sizes;
    }, [allFiles, allFolders]);

    const selectableItems = useMemo(() => [
        ...visibleFolders.map((folder) => ({
            key: "folder:" + folder.path,
            type: "folder",
            name: folder.name,
            path: folder.path,
            folder_path: parentFolderPath(folder.path),
            share_id: folder.share_id,
            object: {
                path: folder.path,
                modified_at: folder.modified_at,
                total_size_bytes: folderSizes.get(String(folder.path || "")) || 0,
            },
        })),
        ...visibleFiles.map((file) => ({
            key: "file:" + file.share_id,
            type: "file",
            name: file.name,
            share_id: file.share_id,
            folder_path: file.folder_path || "",
            object: file,
        })),
    ], [visibleFiles, visibleFolders, folderSizes]);

    const breadcrumbs = useMemo(() => {
        const parts = currentPath.split("/").filter(Boolean);
        const items = [{name: rootFolderName, path: ""}];
        let accumulated = "";
        for (const part of parts) {
            accumulated = accumulated ? accumulated + "/" + part : part;
            items.push({name: part, path: accumulated});
        }
        return items;
    }, [currentPath, rootFolderName]);

    const rootZipDownloadUrl = manifest
        ? publicFolderZipUrl(shareId, rootFolderName)
        : "";

    const navigateToFolder = useCallback((path) => {
        const next = new URLSearchParams(searchParams);
        if (path && knownFolderPaths.has(path)) next.set("path", path);
        else next.delete("path");
        setSearchParams(next);
        setQuery("");
        setSelectedItems(new Set());
        selectionAnchorRef.current = null;
        setContextMenu(null);
    }, [searchParams, knownFolderPaths, setSearchParams]);

    const navigateUp = useCallback(() => {
        if (!currentPath) return;
        navigateToFolder(parentFolderPath(currentPath));
    }, [currentPath, navigateToFolder]);

    const clearSelection = () => {
        setSelectedItems(new Set());
        selectionAnchorRef.current = null;
    };

    const handleSelectItem = (item, event) => {
        if (suppressClickRef.current) {
            suppressClickRef.current = false;
            return;
        }

        const itemIndex = selectableItems.findIndex((candidate) => candidate.key === item.key);
        const anchorIndex = selectableItems.findIndex((candidate) => candidate.key === selectionAnchorRef.current);

        if (event.shiftKey && anchorIndex >= 0 && itemIndex >= 0) {
            const next = event.ctrlKey || event.metaKey ? new Set(selectedItems) : new Set();
            const start = Math.min(anchorIndex, itemIndex);
            const end = Math.max(anchorIndex, itemIndex);
            for (let index = start; index <= end; index += 1) next.add(selectableItems[index].key);
            setSelectedItems(next);
        } else if (event.ctrlKey || event.metaKey) {
            const next = new Set(selectedItems);
            if (next.has(item.key)) next.delete(item.key);
            else next.add(item.key);
            setSelectedItems(next);
            selectionAnchorRef.current = item.key;
        } else {
            setSelectedItems(new Set([item.key]));
            selectionAnchorRef.current = item.key;
        }
    };

    const openItem = useCallback((item) => {
        if (!item) return;
        setContextMenu(null);
        if (item.type === "folder") {
            navigateToFolder(item.path);
        } else if (item.share_id) {
            navigate("/s/" + encodeURIComponent(item.share_id), {state: {previewMetadata: {shareId: item.share_id, name: item.name, description: item.object?.description ?? null}}});
        }
    }, [navigateToFolder, navigate]);

    const handleSurfaceClick = (event) => {
        if (suppressClickRef.current) {
            suppressClickRef.current = false;
            return;
        }
        if (event.target.closest("[data-selection-id], [data-selection-ignore], button, input, textarea, select, a")) return;
        clearSelection();
        setContextMenu(null);
    };

    const handleTouchItemStart = (item) => (event) => {
        if (event.touches.length !== 1) return;
        const gesture = {item, longPressed: false, timer: null};
        touchLongPressRef.current = gesture;
        gesture.timer = window.setTimeout(() => {
            if (touchLongPressRef.current !== gesture) return;
            gesture.longPressed = true;
            const next = new Set(selectedItems);
            next.add(item.key);
            setSelectedItems(next);
            selectionAnchorRef.current = item.key;
            suppressClickRef.current = true;
            window.setTimeout(() => { suppressClickRef.current = false; }, 900);
        }, 430);
    };

    const handleTouchItemEnd = () => {
        const gesture = touchLongPressRef.current;
        if (gesture?.timer) window.clearTimeout(gesture.timer);
        touchLongPressRef.current = null;
    };

    const handleItemContextMenu = (event, item) => {
        event.preventDefault();
        event.stopPropagation();
        if (!selectedItems.has(item.key)) {
            setSelectedItems(new Set([item.key]));
            selectionAnchorRef.current = item.key;
        }
        setCopyStatus("");
        setContextMenu({
            item,
            x: Math.min(event.clientX, window.innerWidth - 230),
            y: Math.min(event.clientY, window.innerHeight - 260),
        });
    };

    const copyPublicLink = async (item) => {
        const path = item.type === "folder"
            ? "/f/" + encodeURIComponent(item.share_id)
            : "/s/" + encodeURIComponent(item.share_id);
        const value = publicShareUrl(path);
        let copied = false;
        try {
            if (navigator.clipboard?.writeText) {
                await navigator.clipboard.writeText(value);
                copied = true;
            }
        } catch {
            copied = false;
        }
        if (!copied) {
            const element = document.createElement("textarea");
            element.value = value;
            element.setAttribute("readonly", "");
            element.style.position = "fixed";
            element.style.opacity = "0";
            document.body.appendChild(element);
            element.select();
            try { copied = document.execCommand("copy"); } catch { copied = false; }
            element.remove();
        }
        setCopyStatus(copied ? "Copied!" : "Copy failed");
    };

    const downloadSelectedItemsZip = async () => {
        const selected = selectableItems.filter((item) => selectedItems.has(item.key));
        if (!selected.length || zipDownloading) return;
        if (selected.length > 500) {
            window.alert("Select no more than 500 items for one ZIP download.");
            return;
        }

        const fileShareIds = selected.filter((item) => item.type === "file").map((item) => item.share_id);
        const folderShareIds = selected.filter((item) => item.type === "folder").map((item) => item.share_id);
        setZipDownloading(true);

        try {
            const response = await fetch(
                API_URL + "/public/download-zip/folder/" + encodeURIComponent(shareId) + "/selection",
                {
                    method: "POST",
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({
                        file_share_ids: fileShareIds,
                        folder_share_ids: folderShareIds,
                    }),
                },
            );
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(data.detail || "Could not prepare the selected ZIP download.");
            if (!data.public_token) throw new Error("The server did not return a ZIP download link.");

            const params = new URLSearchParams({filename: rootFolderName + "-selection.zip"});
            const link = document.createElement("a");
            link.href = API_URL + "/public/download-zip/" + encodeURIComponent(data.public_token) + "?" + params.toString();
            link.rel = "noopener";
            document.body.appendChild(link);
            link.click();
            link.remove();
        } catch (reason) {
            window.alert(reason instanceof Error ? reason.message : "Could not prepare the selected ZIP download.");
        } finally {
            setZipDownloading(false);
        }
    };

    const openDetails = useCallback((item) => {
        setContextMenu(null);
        setDetailsItem(item);
    }, []);

    const scrollToItem = useCallback((item) => {
        const node = selectionSurfaceRef.current
            ? Array.from(selectionSurfaceRef.current.querySelectorAll("[data-selection-id]"))
                .find((element) => element.getAttribute("data-selection-id") === item.key)
            : null;
        node?.scrollIntoView({block: "nearest", inline: "nearest", behavior: "auto"});
    }, []);

    const selectKeyboardItem = useCallback((item, extendRange = false) => {
        if (!item) return;
        if (extendRange) {
            const anchorIndex = selectableItems.findIndex((candidate) => candidate.key === selectionAnchorRef.current);
            const targetIndex = selectableItems.findIndex((candidate) => candidate.key === item.key);
            if (anchorIndex >= 0 && targetIndex >= 0) {
                const next = new Set();
                for (let index = Math.min(anchorIndex, targetIndex); index <= Math.max(anchorIndex, targetIndex); index += 1) {
                    next.add(selectableItems[index].key);
                }
                setSelectedItems(next);
            } else {
                setSelectedItems(new Set([item.key]));
                selectionAnchorRef.current = item.key;
            }
        } else {
            setSelectedItems(new Set([item.key]));
            selectionAnchorRef.current = item.key;
        }
        scrollToItem(item);
    }, [scrollToItem, selectableItems]);

    useEffect(() => {
        const handleMouseDown = (event) => {
            if (event.button !== 0) return;
            if (event.target.closest("[data-selection-ignore], button, input, textarea, select, a")) return;

            const itemNode = event.target.closest("[data-selection-id]");
            const itemKey = itemNode?.getAttribute("data-selection-id") || null;
            const currentSelection = selectedItemsRef.current;
            dragStateRef.current = {
                startX: event.clientX,
                startY: event.clientY,
                moved: false,
                baseSelection: new Set(currentSelection),
                preserve: event.ctrlKey || event.metaKey || event.shiftKey || Boolean(itemKey && currentSelection.has(itemKey)),
            };

            // Preserve normal click/double-click behavior on an item. Blank-space
            // drags can prevent browser text selection from the initial pointer-down.
            if (!itemNode) event.preventDefault();
        };

        const handleMouseMove = (event) => {
            const drag = dragStateRef.current;
            if (!drag) return;

            if (!drag.moved && Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) < 4) return;
            drag.moved = true;
            suppressClickRef.current = true;
            event.preventDefault();

            const left = Math.min(drag.startX, event.clientX);
            const top = Math.min(drag.startY, event.clientY);
            const right = Math.max(drag.startX, event.clientX);
            const bottom = Math.max(drag.startY, event.clientY);
            const surfaceRect = selectionSurfaceRef.current?.getBoundingClientRect();
            if (!surfaceRect) return;

            setMarquee({
                left: left - surfaceRect.left,
                top: top - surfaceRect.top,
                width: right - left,
                height: bottom - top,
            });

            const next = drag.preserve ? new Set(drag.baseSelection) : new Set();
            const nodes = selectionSurfaceRef.current.querySelectorAll("[data-selection-id]");
            nodes.forEach((node) => {
                const rect = node.getBoundingClientRect();
                const intersects = rect.right >= left && rect.left <= right && rect.bottom >= top && rect.top <= bottom;
                if (intersects) {
                    const key = node.getAttribute("data-selection-id");
                    if (key) next.add(key);
                }
            });
            setSelectedItems(next);
            const lastSelected = selectableItems.filter((item) => next.has(item.key)).at(-1);
            if (lastSelected) selectionAnchorRef.current = lastSelected.key;
        };

        const handleMouseUp = () => {
            const drag = dragStateRef.current;
            if (drag?.moved) {
                window.setTimeout(() => { suppressClickRef.current = false; }, 120);
            }
            dragStateRef.current = null;
            setMarquee(null);
        };

        // Listen at page level rather than only on the centered file-list column.
        // This lets users begin a marquee drag from the empty side margins too.
        window.addEventListener("mousedown", handleMouseDown);
        window.addEventListener("mousemove", handleMouseMove);
        window.addEventListener("mouseup", handleMouseUp);
        return () => {
            window.removeEventListener("mousedown", handleMouseDown);
            window.removeEventListener("mousemove", handleMouseMove);
            window.removeEventListener("mouseup", handleMouseUp);
        };
    }, [selectableItems]);

    useEffect(() => {
        const onKeyDown = (event) => {
            if (contextMenu) {
                if (event.key === "Escape") {
                    event.preventDefault();
                    setContextMenu(null);
                }
                return;
            }
            if (detailsItem) return;

            const target = event.target;
            const isSearchInput = target instanceof HTMLElement && Boolean(target.closest("[data-public-file-search]"));
            const isEditable = target instanceof HTMLElement
                && (target.isContentEditable || Boolean(target.closest("input, textarea, select, [contenteditable='true']")));
            if (event.key === "Escape" && isSearchInput) {
                event.preventDefault();
                target.blur();
                return;
            }

            if (isSearchInput && normalizedQuery && !event.ctrlKey && !event.metaKey) {
                if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                    if (!selectableItems.length) return;
                    event.preventDefault();
                    const selectedIndex = selectableItems.findIndex((item) => selectedItems.has(item.key));
                    const nextIndex = selectedIndex < 0
                        ? (event.key === "ArrowDown" ? 0 : selectableItems.length - 1)
                        : Math.max(0, Math.min(selectableItems.length - 1, selectedIndex + (event.key === "ArrowDown" ? 1 : -1)));
                    selectKeyboardItem(selectableItems[nextIndex]);
                    return;
                }
                if (event.key === "Enter") {
                    const selected = selectableItems.filter((item) => selectedItems.has(item.key));
                    const targetItem = selected.length === 1 ? selected[0] : selected.length === 0 ? selectableItems[0] : null;
                    if (!targetItem) return;
                    event.preventDefault();
                    if (event.altKey) openDetails(targetItem);
                    else openItem(targetItem);
                    return;
                }
            }
            if (isEditable) return;

            if (event.altKey && event.key === "Enter") {
                const selected = selectableItems.filter((item) => selectedItems.has(item.key));
                if (selected.length === 1) {
                    event.preventDefault();
                    openDetails(selected[0]);
                }
                return;
            }

            if (event.key === "Backspace" || (event.altKey && event.key === "ArrowUp")) {
                // Prevent browser history navigation even when already at the share root.
                event.preventDefault();
                if (currentPath) navigateUp();
                return;
            }

            if (event.key === "Escape") {
                if (selectedItems.size) {
                    event.preventDefault();
                    clearSelection();
                }
                return;
            }

            if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "a") {
                event.preventDefault();
                setSelectedItems(new Set(selectableItems.map((item) => item.key)));
                selectionAnchorRef.current = selectableItems[0]?.key || null;
                return;
            }

            if (event.ctrlKey && !event.metaKey && !event.altKey && ["ArrowUp", "ArrowDown"].includes(event.key)) {
                const selectedIndices = selectableItems
                    .map((item, index) => selectedItems.has(item.key) ? index : -1)
                    .filter((index) => index >= 0);
                if (!selectedIndices.length) return;
                const nextIndex = event.key === "ArrowDown"
                    ? Math.max(...selectedIndices) + 1
                    : Math.min(...selectedIndices) - 1;
                const nextItem = selectableItems[nextIndex];
                if (!nextItem) return;
                event.preventDefault();
                const next = new Set(selectedItems);
                next.add(nextItem.key);
                setSelectedItems(next);
                selectionAnchorRef.current = nextItem.key;
                scrollToItem(nextItem);
                return;
            }

            if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(event.key)
                && !event.ctrlKey && !event.metaKey && !event.altKey) {
                if (!selectableItems.length) return;
                event.preventDefault();
                const direction = {
                    ArrowUp: {axis: "y", sign: -1, fallback: -1},
                    ArrowDown: {axis: "y", sign: 1, fallback: 1},
                    ArrowLeft: {axis: "x", sign: -1, fallback: -1},
                    ArrowRight: {axis: "x", sign: 1, fallback: 1},
                }[event.key];
                const currentKey = selectedItems.has(selectionAnchorRef.current)
                    ? selectionAnchorRef.current
                    : selectableItems.find((item) => selectedItems.has(item.key))?.key;
                const currentIndex = selectableItems.findIndex((item) => item.key === currentKey);
                let nextItem = null;

                if (currentKey && currentIndex >= 0) {
                    const nodes = selectionSurfaceRef.current
                        ? Array.from(selectionSurfaceRef.current.querySelectorAll("[data-selection-id]"))
                        : [];
                    const currentNode = nodes.find((node) => node.getAttribute("data-selection-id") === currentKey);
                    if (currentNode) {
                        const rect = currentNode.getBoundingClientRect();
                        const centerX = rect.left + rect.width / 2;
                        const centerY = rect.top + rect.height / 2;
                        let bestScore = Infinity;
                        for (const node of nodes) {
                            const key = node.getAttribute("data-selection-id");
                            if (!key || key === currentKey) continue;
                            const candidate = selectableItems.find((item) => item.key === key);
                            if (!candidate) continue;
                            const candidateRect = node.getBoundingClientRect();
                            const dx = candidateRect.left + candidateRect.width / 2 - centerX;
                            const dy = candidateRect.top + candidateRect.height / 2 - centerY;
                            const primaryDelta = direction.axis === "x" ? dx * direction.sign : dy * direction.sign;
                            if (primaryDelta <= 2) continue;
                            const crossDelta = Math.abs(direction.axis === "x" ? dy : dx);
                            const score = primaryDelta + crossDelta * 2;
                            if (score < bestScore) {
                                bestScore = score;
                                nextItem = candidate;
                            }
                        }
                    }
                    if (!nextItem) {
                        nextItem = selectableItems[Math.max(0, Math.min(selectableItems.length - 1, currentIndex + direction.fallback))];
                    }
                } else {
                    nextItem = direction.fallback < 0 ? selectableItems[selectableItems.length - 1] : selectableItems[0];
                }

                if (nextItem) selectKeyboardItem(nextItem, event.shiftKey);
                return;
            }

            if (event.key === "Enter") {
                const selected = selectableItems.filter((item) => selectedItems.has(item.key));
                if (selected.length === 1) {
                    event.preventDefault();
                    openItem(selected[0]);
                }
            }
        };

        window.addEventListener("keydown", onKeyDown);
        return () => window.removeEventListener("keydown", onKeyDown);
    }, [contextMenu, currentPath, detailsItem, navigateUp, normalizedQuery, openDetails, openItem, scrollToItem, selectKeyboardItem, selectableItems, selectedItems]);

    const handleKeyboardContextMenu = (event, item) => {
        event.preventDefault();
        handleItemContextMenu({
            preventDefault: () => {},
            stopPropagation: () => {},
            clientX: Math.min(window.innerWidth - 240, window.innerWidth / 2),
            clientY: Math.min(window.innerHeight - 280, window.innerHeight / 2),
        }, item);
    };

    return (
        <div className="min-h-screen w-full min-w-0 overflow-x-hidden bg-[#1c1c1c] text-[#e8f0eb]" style={{fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"}}>
            <header className="sticky top-0 z-20 border-b border-[#29362e] bg-[#111713]/95 backdrop-blur">
                <div className="mx-auto flex h-16 max-w-6xl items-center justify-between gap-4 px-4 sm:px-6">
                    <Link to="/" className="flex min-w-0 items-center gap-2.5" aria-label="StoreLimitless home">
                        <span className="material-symbols-outlined text-[25px] text-[#3ecf8e]" aria-hidden="true">cloud</span>
                        <span className="truncate text-sm font-semibold tracking-wide text-white">StoreLimitless</span>
                    </Link>
                    <div className="flex shrink-0 items-center gap-3">
                        <span className="hidden rounded-full border border-[#3ecf8e]/25 bg-[#3ecf8e]/10 px-3 py-1 text-[11px] font-medium text-[#83e3b5] sm:inline-flex">PUBLIC · READ ONLY</span>
                        <ThemeToggle/>
                    </div>
                </div>
            </header>

            <main className="mx-auto w-full min-w-0 max-w-6xl px-4 py-8 sm:px-6 sm:py-10">
                {loading ? (
                    <div className="flex min-h-[50vh] flex-col items-center justify-center gap-3 text-sm text-[#9aaba0]">
                        <span className="material-symbols-outlined animate-spin text-3xl text-[#3ecf8e]" aria-hidden="true">progress_activity</span>
                        Loading shared folder…
                    </div>
                ) : error ? (
                    <section className="mx-auto flex min-h-[45vh] max-w-lg flex-col items-center justify-center text-center">
                        <span className="material-symbols-outlined text-5xl text-[#ff8589]" aria-hidden="true">folder_off</span>
                        <h1 className="mt-4 text-lg font-semibold text-white">Folder unavailable</h1>
                        <p className="mt-2 text-sm leading-6 text-[#9aaba0]">{error}</p>
                    </section>
                ) : manifest ? (
                    <>
                        <section className="rounded-2xl border border-[#293b30] bg-gradient-to-br from-[#18231c] to-[#121a15] p-5 sm:p-7">
                            <div className="flex flex-col gap-5 sm:flex-row sm:items-start">
                                <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-xl border border-[#3ecf8e]/20 bg-[#3ecf8e]/10 text-[#3ecf8e]">
                                    <span className="material-symbols-outlined text-3xl" aria-hidden="true">folder</span>
                                </div>
                                <div className="min-w-0 flex-1">
                                    <p className="text-[10px] font-semibold uppercase tracking-[0.2em] text-[#83a18d]">Public folder</p>
                                    <h1 className="mt-1 break-words text-2xl font-semibold text-white sm:text-3xl">{rootFolderName}</h1>
                                    <p className="mt-2 text-xs text-[#91a396]">Read-only access · Updated {formatTimestamp(manifest.folder?.modified_at)}</p>
                                </div>
                                <div className="grid grid-cols-3 gap-2 sm:min-w-[300px]">
                                    <div className="rounded-lg border border-[#34483a] bg-black/15 px-3 py-2.5">
                                        <p className="text-[10px] text-[#91a396]">Files</p>
                                        <p className="mt-1 text-lg font-semibold tabular-nums text-white">{allFiles.length}</p>
                                    </div>
                                    <div className="rounded-lg border border-[#34483a] bg-black/15 px-3 py-2.5">
                                        <p className="text-[10px] text-[#91a396]">Folders</p>
                                        <p className="mt-1 text-lg font-semibold tabular-nums text-white">{allFolders.length}</p>
                                    </div>
                                    <div className="rounded-lg border border-[#34483a] bg-black/15 px-3 py-2.5">
                                        <p className="text-[10px] text-[#91a396]">Total size</p>
                                        <p className="mt-1 truncate text-lg font-semibold tabular-nums text-white" title={formatFileSize(totalBytes)}>{formatFileSize(totalBytes)}</p>
                                    </div>
                                </div>
                            </div>
                        </section>

                        <div className="mt-7 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                            <div className="min-w-0">
                                <h2 className="text-base font-semibold text-white">Contents</h2>
                                <p className="mt-1 text-xs text-[#91a396]">
                                    {isSearching
                                        ? "Search results across this shared folder."
                                        : currentPath
                                            ? "Showing items directly inside this folder."
                                            : "Showing the shared folder's top-level contents."}
                                </p>
                            </div>
                            <div className="flex w-full flex-col gap-2 sm:w-auto sm:flex-row sm:items-center">
                                <label className="relative block w-full sm:w-64">
                                    <span className="material-symbols-outlined absolute left-3 top-1/2 -translate-y-1/2 text-[18px] text-[#718477]" aria-hidden="true">search</span>
                                    <input value={query} onChange={(event) => setQuery(event.target.value)}
                                           placeholder="Search shared folder…" aria-label="Search shared folder contents"
                                           data-public-file-search="true"
                                           className="h-10 w-full rounded-lg border border-[#34483a] bg-[#0c110e] pl-9 pr-3 text-sm text-white outline-none placeholder:text-[#718477] focus:border-[#3ecf8e]"/>
                                </label>
                                {selectedItems.size > 0 && (
                                    <button type="button" data-selection-ignore onClick={() => void downloadSelectedItemsZip()}
                                            disabled={zipDownloading}
                                            className="inline-flex h-10 shrink-0 items-center justify-center gap-2 rounded-lg border border-[#3a7655] bg-[#1c3f2d] px-4 text-sm font-semibold text-[#d5f6e4] transition-colors hover:bg-[#24543a] disabled:cursor-wait disabled:opacity-60">
                                        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">{zipDownloading ? "progress_activity" : "folder_zip"}</span>
                                        {zipDownloading ? "Preparing ZIP…" : "Download selection ZIP (" + selectedItems.size + ")"}
                                    </button>
                                )}
                                <a href={rootZipDownloadUrl}
                                   className="inline-flex h-10 shrink-0 items-center justify-center gap-2 rounded-lg border border-[#2e8058] bg-[#17643d] px-4 text-sm font-semibold text-white transition-colors hover:bg-[#1d794a]"
                                   aria-label="Download the shared folder root as a ZIP archive">
                                    <span className="material-symbols-outlined text-[18px]" aria-hidden="true">folder_zip</span>
                                    Download shared ZIP
                                </a>
                            </div>
                        </div>

                        <nav aria-label="Folder breadcrumbs"
                             className="mt-4 flex w-full min-w-0 max-w-full flex-wrap items-center gap-1.5 rounded-lg border border-[#293b30] bg-[#151d18] px-3 py-2.5">
                            {breadcrumbs.map((crumb, index) => (
                                <span key={crumb.path || "root"} className="inline-flex min-w-0 items-center gap-1.5">
                                    {index > 0 && <span className="material-symbols-outlined shrink-0 text-[16px] text-[#607366]" aria-hidden="true">chevron_right</span>}
                                    {index === breadcrumbs.length - 1 ? (
                                        <span className="max-w-full truncate text-xs font-semibold text-white" aria-current="page">{crumb.name}</span>
                                    ) : (
                                        <button type="button" onClick={() => navigateToFolder(crumb.path)}
                                                className="max-w-full truncate text-xs text-[#91a396] transition-colors hover:text-[#83e3b5]">
                                            {crumb.name}
                                        </button>
                                    )}
                                </span>
                            ))}
                        </nav>

                        <div className="mt-5 flex min-h-[180px] flex-col gap-4">
                            <div ref={selectionSurfaceRef}
                                 onClick={handleSurfaceClick}
                                 onContextMenu={(event) => {
                                     if (!event.target.closest("[data-selection-id]")) {
                                         event.preventDefault();
                                         setContextMenu(null);
                                     }
                                 }}
                                 className="dashboard-selection-surface relative min-h-[70vh] w-full min-w-0 select-none overflow-x-hidden pb-[38vh]">
                                {visibleFolders.length > 0 && (
                                    <section className="mb-8">
                                        <h3 className="mb-3 flex items-center gap-2 text-sm font-medium text-[#b4b4b4]">
                                            <span className="material-symbols-outlined text-[18px] text-[#898989]" aria-hidden="true">folder</span>
                                            {isSearching ? "Matching folders" : "Folders"}
                                        </h3>
                                        <div className="grid min-w-0 grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5" role="listbox" aria-label="Folders" aria-multiselectable="true">
                                            {visibleFolders.map((folder) => {
                                                const item = selectableItems.find((candidate) => candidate.key === "folder:" + folder.path);
                                                const isSelected = selectedItems.has(item?.key);
                                                return (
                                                    <div key={folder.path} role="option" aria-selected={isSelected}
                                                         data-selection-id={item?.key}
                                                         onClick={(event) => item && handleSelectItem(item, event)}
                                                         onDoubleClick={(event) => {
                                                             event.preventDefault();
                                                             if (!suppressClickRef.current && item) openItem(item);
                                                         }}
                                                         onTouchStart={item ? handleTouchItemStart(item) : undefined}
                                                         onTouchEnd={handleTouchItemEnd}
                                                         onTouchCancel={handleTouchItemEnd}
                                                         onContextMenu={(event) => item && handleItemContextMenu(event, item)}
                                                         onKeyDown={(event) => {
                                                             if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
                                                                 handleKeyboardContextMenu(event, item);
                                                             }
                                                         }}
                                                         className={"group relative min-w-0 cursor-default rounded-lg border p-4 text-left transition-all duration-200 ease-out motion-reduce:transition-none " + (isSelected
                                                             ? "border-[#3ecf8e]/60 bg-[#3ecf8e]/[0.08] ring-1 ring-[#3ecf8e]/30"
                                                             : "border-[#2e2e2e] bg-[#1f1f1f] hover:border-[#4d4d4d] hover:bg-[#232323]")}>
                                                        <span className="material-symbols-outlined text-[36px] text-[#898989] transition-colors group-hover:text-[#3ecf8e]"
                                                              style={{fontVariationSettings: "'FILL' 1"}} aria-hidden="true">folder</span>
                                                        <p className="mt-3 truncate text-sm text-[#fafafa]" title={folder.name}>{folder.name}</p>
                                                        {isSearching && <p className="mt-1 truncate text-[11px] text-[#707070]" title={folder.path}>{folder.path}</p>}
                                                    </div>
                                                );
                                            })}
                                        </div>
                                    </section>
                                )}

                                {visibleFiles.length > 0 && (
                                    <section className="mb-2">
                                        <h3 className="mb-3 flex items-center gap-2 text-sm font-medium text-[#b4b4b4]">
                                            <span className="material-symbols-outlined text-[18px] text-[#898989]" aria-hidden="true">description</span>
                                            Files
                                        </h3>
                                        <div className="overflow-hidden rounded-lg border border-[#2e2e2e] bg-[#1c1c1c]" role="listbox" aria-label="Files" aria-multiselectable="true">
                                            <div className="grid grid-cols-12 gap-2 border-b border-[#2e2e2e] bg-[#1f1f1f] px-4 py-2.5 sm:grid-cols-[minmax(0,2.7fr)_minmax(100px,0.8fr)_minmax(64px,0.35fr)_minmax(110px,0.55fr)_36px]">
                                                <div className="col-span-8 text-xs font-medium text-[#898989] sm:col-auto">Name</div>
                                                <div className="hidden text-xs font-medium text-[#898989] sm:block">Description</div>
                                                <div className="col-span-1 hidden text-xs font-medium text-[#898989] sm:col-auto sm:block">Size</div>
                                                <div className="col-span-3 text-xs font-medium text-[#898989] sm:col-auto">Modified</div>
                                                <div className="col-span-1 sm:col-auto" aria-hidden="true"/>
                                            </div>
                                            {visibleFiles.map((file, index) => {
                                                const item = selectableItems.find((candidate) => candidate.key === "file:" + file.share_id);
                                                const isSelected = selectedItems.has(item?.key);
                                                const isLast = index === visibleFiles.length - 1;
                                                const icon = getFileIcon(file.name);
                                                return (
                                                    <div key={file.share_id} role="option" aria-selected={isSelected}
                                                         data-selection-id={item?.key}
                                                         onClick={(event) => item && handleSelectItem(item, event)}
                                                         onDoubleClick={(event) => {
                                                             event.preventDefault();
                                                             if (!suppressClickRef.current && item) openItem(item);
                                                         }}
                                                         onTouchStart={item ? handleTouchItemStart(item) : undefined}
                                                         onTouchEnd={handleTouchItemEnd}
                                                         onTouchCancel={handleTouchItemEnd}
                                                         onContextMenu={(event) => item && handleItemContextMenu(event, item)}
                                                         onKeyDown={(event) => {
                                                             if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
                                                                 handleKeyboardContextMenu(event, item);
                                                             }
                                                         }}
                                                         className={"group grid cursor-default grid-cols-12 items-center gap-2 px-4 py-2.5 transition-all duration-200 ease-out motion-reduce:transition-none sm:grid-cols-[minmax(0,2.7fr)_minmax(100px,0.8fr)_minmax(64px,0.35fr)_minmax(110px,0.55fr)_36px] " + (isSelected
                                                             ? "bg-[#3ecf8e]/[0.08] ring-1 ring-inset ring-[#3ecf8e]/35"
                                                             : "hover:bg-[#232323]") + (isLast ? "" : " border-b border-[#2e2e2e]")}>
                                                        <div className="col-span-8 flex min-w-0 items-center gap-3 sm:col-auto">
                                                            <span className={"material-symbols-outlined text-[18px] " + icon.color} aria-hidden="true">{icon.icon}</span>
                                                            <div className="min-w-0">
                                                                <p className="block max-w-full truncate text-left text-sm text-[#fafafa] transition-colors hover:text-white" title={file.name}>{file.name}</p>
                                                                <p className="mt-0.5 text-xs text-[#707070] sm:hidden">
                                                                    {formatFileSize(file.size)} · {formatDate(file.modified_at)}{file.description ? " · " + file.description : ""}
                                                                </p>
                                                                {isSearching && <p className="mt-0.5 hidden truncate text-[11px] text-[#707070] sm:block" title={file.folder_path || rootFolderName}>{file.folder_path || rootFolderName}</p>}
                                                            </div>
                                                        </div>
                                                        <div className="hidden min-w-0 truncate text-xs text-[#a8b5ad] sm:block" title={file.description || "Metadata unavailable"}>{file.description || "—"}</div>
                                                        <div className="col-span-1 hidden font-mono text-xs text-[#898989] sm:col-auto sm:block">{formatFileSize(file.size)}</div>
                                                        <div className="col-span-3 min-w-0 text-xs text-[#898989] sm:col-auto">
                                                            <span className="inline-block max-w-full truncate">{formatDate(file.modified_at)}</span>
                                                        </div>
                                                        <div data-selection-ignore className="col-span-1 flex justify-end sm:col-auto">
                                                            <a href={publicFileDownloadUrl(file.share_id)}
                                                               className="inline-flex h-8 w-8 items-center justify-center rounded-md text-[#898989] transition-colors hover:bg-[#17643d]/30 hover:text-[#b8f0d1]"
                                                               aria-label={"Download " + file.name} title="Download">
                                                                <span className="material-symbols-outlined text-[18px]" aria-hidden="true">download</span>
                                                            </a>
                                                        </div>
                                                    </div>
                                                );
                                            })}
                                        </div>
                                    </section>
                                )}

                                {!visibleFolders.length && !visibleFiles.length && (
                                    <div className="flex flex-col items-center justify-center py-24 text-[#898989]">
                                        <span className="material-symbols-outlined mb-4 text-[48px] text-[#4d4d4d]" aria-hidden="true">{isSearching ? "search_off" : "folder_open"}</span>
                                        <p className="text-sm font-medium text-[#fafafa]">{isSearching ? "No matching files or folders" : "This folder is empty"}</p>
                                    </div>
                                )}

                                <div aria-hidden="true" className="h-[38vh] min-h-[260px] w-full cursor-crosshair"/>
                                {marquee && (
                                    <div aria-hidden="true" className="pointer-events-none absolute z-30 rounded-sm border border-[#3ecf8e] bg-[#3ecf8e]/15"
                                         style={{left: marquee.left, top: marquee.top, width: marquee.width, height: marquee.height}}/>
                                )}
                            </div>

                        </div>
                        <p className="mt-4 text-center text-[11px] text-[#718477]">Shared publicly by StoreLimitless · Viewing only</p>
                    </>
                ) : null}
            </main>

            {contextMenu && (
                <div className="fixed inset-0 z-[280]" onMouseDown={() => setContextMenu(null)} onContextMenu={(event) => {event.preventDefault(); setContextMenu(null);}}>
                    <div role="menu" className="absolute min-w-[210px] overflow-hidden rounded-lg border border-[#3a483e] bg-[#171f19] py-1 shadow-2xl shadow-black/50"
                         style={{left: contextMenu.x, top: contextMenu.y}}
                         onMouseDown={(event) => event.stopPropagation()}>
                        <p className="truncate border-b border-[#29362e] px-3 py-2 text-xs font-medium text-[#91a396]" title={contextMenu.item.name}>{contextMenu.item.name}</p>
                        <button type="button" role="menuitem" onClick={() => openItem(contextMenu.item)}
                                className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-[#e8f0eb] hover:bg-white/[0.06]">
                            <span className="material-symbols-outlined text-[17px]" aria-hidden="true">{contextMenu.item.type === "folder" ? "folder_open" : "open_in_new"}</span>
                            Open
                        </button>
                        {contextMenu.item.type === "folder" ? (
                            <a role="menuitem" href={publicFolderZipUrl(contextMenu.item.share_id, contextMenu.item.name)}
                               onClick={() => setContextMenu(null)}
                               className="flex items-center gap-2 px-3 py-2 text-sm text-[#e8f0eb] hover:bg-white/[0.06]">
                                <span className="material-symbols-outlined text-[17px]" aria-hidden="true">folder_zip</span>
                                Download folder ZIP
                            </a>
                        ) : (
                            <a role="menuitem" href={publicFileDownloadUrl(contextMenu.item.share_id)}
                               onClick={() => setContextMenu(null)}
                               className="flex items-center gap-2 px-3 py-2 text-sm text-[#e8f0eb] hover:bg-white/[0.06]">
                                <span className="material-symbols-outlined text-[17px]" aria-hidden="true">download</span>
                                Download
                            </a>
                        )}
                        <button type="button" role="menuitem" onClick={() => openDetails(contextMenu.item)}
                                className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-[#e8f0eb] hover:bg-white/[0.06]">
                            <span className="material-symbols-outlined text-[17px]" aria-hidden="true">info</span>
                            Details
                        </button>
                        <button type="button" role="menuitem" onClick={() => void copyPublicLink(contextMenu.item)}
                                className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-[#e8f0eb] hover:bg-white/[0.06]">
                            <span className="material-symbols-outlined text-[17px]" aria-hidden="true">link</span>
                            {copyStatus || "Copy public link"}
                        </button>
                    </div>
                </div>
            )}

            {detailsItem && <PublicItemDetailsModal item={detailsItem} rootName={rootFolderName} onClose={() => setDetailsItem(null)}/>}
        </div>
    );
}
