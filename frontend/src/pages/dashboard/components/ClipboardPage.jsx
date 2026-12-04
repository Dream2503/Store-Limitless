import {useModalBack} from "../../../useModalBack.js";
import {useCallback, useEffect, useRef, useState} from "react";
import {useNavigate} from "react-router-dom";
import {API_URL, getDirectUploadApiUrl} from "../../../api.js";
import {ThemeToggle} from "../../../ThemeContext.jsx";
import {endAuthSession, getToken} from "../utils.js";
import {readClipboardCache, syncClipboardCache, writeClipboardCache} from "../clipboardCache.js";
import {PDFDocumentViewer} from "./FileContentPreview.jsx";

const CLIPBOARD_IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);
const MAX_CLIPBOARD_FILE_BYTES = 10_000_000;

function readBlobAsDataUrl(blob) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => typeof reader.result === "string"
            ? resolve(reader.result)
            : reject(new Error("Could not read this clipboard file."));
        reader.onerror = () => reject(new Error("Could not read this clipboard file."));
        reader.readAsDataURL(blob);
    });
}

function inferClipboardMimeType(file) {
    if (file.type) return file.type.toLowerCase();
    const extension = String(file.name || "").split(".").pop().toLowerCase();
    const knownTypes = {
        pdf: "application/pdf",
        mp3: "audio/mpeg",
        m4a: "audio/mp4",
        aac: "audio/aac",
        wav: "audio/wav",
        ogg: "audio/ogg",
        opus: "audio/opus",
        flac: "audio/flac",
        mp4: "video/mp4",
        mkv: "video/x-matroska",
        png: "image/png",
        jpg: "image/jpeg",
        jpeg: "image/jpeg",
        webp: "image/webp",
        gif: "image/gif",
        avif: "image/avif",
        svg: "image/svg+xml",
    };
    return knownTypes[extension] || "application/octet-stream";
}

async function prepareClipboardFile(source) {
    if (!(source instanceof Blob)) throw new Error("Choose or paste a file first.");
    if (source.size >= MAX_CLIPBOARD_FILE_BYTES) {
        throw new Error("Clipboard files must be strictly smaller than 10 MB.");
    }
    if (source.size <= 0) throw new Error("Empty files cannot be saved to the clipboard.");

    const rawDataUrl = await readBlobAsDataUrl(source);
    const mimeType = inferClipboardMimeType(source);
    const comma = rawDataUrl.indexOf(",");
    if (comma < 0) throw new Error("Could not prepare this clipboard file.");
    // FileReader may use application/octet-stream when a pasted File has no
    // browser MIME type. Rebuild only the Data URL header using the MIME type
    // inferred from its filename; the original base64 bytes remain untouched.
    const dataUrl = `data:${mimeType};base64,${rawDataUrl.slice(comma + 1)}`;
    const name = String(source.name || "Clipboard file").trim().slice(0, 255) || "Clipboard file";
    return {dataUrl, mimeType, name, size: source.size};
}

function getClipboardItemData(item) {
    if (item?.type === "image") return item.image_data || "";
    if (item?.type === "file") return item.file_data || "";
    return "";
}

function getClipboardItemMimeType(item) {
    if (item?.mime_type) return String(item.mime_type).toLowerCase();
    const header = getClipboardItemData(item).split(",", 1)[0] || "";
    return header.startsWith("data:") ? header.slice(5).replace(";base64", "").toLowerCase() : "";
}

function isClipboardImage(item) {
    return item?.type === "image" || getClipboardItemMimeType(item).startsWith("image/");
}

function isClipboardPreviewable(item) {
    const mimeType = getClipboardItemMimeType(item);
    return isClipboardImage(item) || mimeType === "application/pdf" || mimeType.startsWith("audio/");
}

function clipboardDataToBlob(dataUrl, fallbackMimeType = "application/octet-stream") {
    const [header, encoded] = String(dataUrl || "").split(",", 2);
    if (!encoded) throw new Error("This saved clipboard file is empty or invalid.");
    const mimeType = header?.startsWith("data:")
        ? header.slice(5).replace(";base64", "")
        : fallbackMimeType;
    const binary = atob(encoded);
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
    return new Blob([bytes], {type: mimeType || fallbackMimeType});
}

async function copyImageToClipboard(item) {
    if (!window.isSecureContext || !navigator.clipboard?.write || typeof ClipboardItem === "undefined") {
        throw new Error("Your browser does not support copying images to the system clipboard here.");
    }

    const [header, encoded] = String(item.image_data || "").split(",", 2);
    const mimeType = item.mime_type || header?.slice(5).replace(";base64", "");
    if (!encoded || !CLIPBOARD_IMAGE_TYPES.has(mimeType)) {
        throw new Error("This saved clipboard image is invalid.");
    }
    const binary = atob(encoded);
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
    let imageBlob = new Blob([bytes], {type: mimeType});

    // Chromium's system clipboard write support is most consistent with PNG.
    // Convert JPEG/WebP clips to PNG before copying them back to the OS clipboard.
    if (mimeType !== "image/png") {
        const bitmap = await createImageBitmap(imageBlob);
        try {
            const canvas = document.createElement("canvas");
            canvas.width = bitmap.width;
            canvas.height = bitmap.height;
            const context = canvas.getContext("2d");
            if (!context) throw new Error("Could not prepare this image for the system clipboard.");
            context.drawImage(bitmap, 0, 0);
            imageBlob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
            if (!imageBlob) throw new Error("Could not convert this image for the system clipboard.");
        } finally {
            bitmap.close?.();
        }
    }

    await navigator.clipboard.write([new ClipboardItem({"image/png": imageBlob})]);
}


function formatCreatedAt(value) {
    if (!value) return "Saved";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "Saved";
    return date.toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        year: "numeric",
        hour: "numeric",
        minute: "2-digit",
    });
}

async function copyTextToClipboard(value) {
    if (navigator.clipboard?.writeText && window.isSecureContext) {
        await navigator.clipboard.writeText(value);
        return;
    }

    const textarea = document.createElement("textarea");
    textarea.value = value;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.opacity = "0";
    textarea.style.pointerEvents = "none";
    document.body.appendChild(textarea);
    textarea.select();
    const copied = document.execCommand("copy");
    textarea.remove();

    if (!copied) throw new Error("Your browser did not allow clipboard access.");
}

/**
 * Account-synchronised text and image clipboard. Entries are stored by the API,
 * not in browser storage, so the same signed-in account can access them
 * from another device.
 */
export default function ClipboardPage() {
    const navigate = useNavigate();
    const [items, setItems] = useState([]);
    const [loading, setLoading] = useState(true);
    const [refreshing, setRefreshing] = useState(false);
    const [composerOpen, setComposerOpen] = useState(false);
    const [draft, setDraft] = useState("");
    const [fileDraft, setFileDraft] = useState(null);
    const [preparingFile, setPreparingFile] = useState(false);
    const [saving, setSaving] = useState(false);
    const [deletingId, setDeletingId] = useState(null);
    const [copiedId, setCopiedId] = useState(null);
    const [previewItem, setPreviewItem] = useState(null);
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const textareaRef = useRef(null);
    const fileInputRef = useRef(null);
    const feedbackTimerRef = useRef(null);
    const [previewUrl, setPreviewUrl] = useState("");
    useModalBack(composerOpen, () => {
        if (saving || preparingFile) return;
        setComposerOpen(false); setDraft(""); setFileDraft(null); setError("");
    }, 200);
    useModalBack(Boolean(previewItem), () => setPreviewItem(null), 300);

    const loadClipboard = useCallback(async ({quiet = false} = {}) => {
        const token = getToken();
        if (!token) {
            navigate("/login", {replace: true});
            return;
        }

        if (quiet) setRefreshing(true);
        else setLoading(true);
        setError("");

        try {
            // Paint the last account snapshot immediately, including on Android
            // WebView cold starts, while the authoritative backend copy syncs.
            const cachedItems = await readClipboardCache(token);
            if (getToken() !== token) return;
            if (Array.isArray(cachedItems)) {
                setItems(cachedItems);
                setLoading(false);
            }

            const freshItems = await syncClipboardCache(token);
            if (getToken() !== token) return;
            setItems(freshItems);
        } catch (loadError) {
            setError(loadError instanceof Error ? loadError.message : "Could not load your clipboard.");
        } finally {
            setLoading(false);
            setRefreshing(false);
        }
    }, [navigate]);

    useEffect(() => {
        void loadClipboard();
    }, [loadClipboard]);

    useEffect(() => () => {
        if (feedbackTimerRef.current !== null) window.clearTimeout(feedbackTimerRef.current);
    }, []);

    useEffect(() => {
        if (!previewItem) {
            setPreviewUrl("");
            return undefined;
        }

        let objectUrl = "";
        try {
            const dataUrl = getClipboardItemData(previewItem);
            const blob = clipboardDataToBlob(dataUrl, getClipboardItemMimeType(previewItem));
            objectUrl = URL.createObjectURL(blob);
            setPreviewUrl(objectUrl);
        } catch (previewError) {
            setError(previewError instanceof Error ? previewError.message : "Could not prepare this preview.");
        }

        const previousOverflow = document.body.style.overflow;
        const handleKeyDown = (event) => {
            if (event.key === "Escape") setPreviewItem(null);
        };

        document.body.style.overflow = "hidden";
        window.addEventListener("keydown", handleKeyDown);
        return () => {
            document.body.style.overflow = previousOverflow;
            window.removeEventListener("keydown", handleKeyDown);
            if (objectUrl) URL.revokeObjectURL(objectUrl);
        };
    }, [previewItem]);

    const openComposer = useCallback(() => {
        setDraft("");
        setFileDraft(null);
        setPreparingFile(false);
        setError("");
        setNotice("");
        setComposerOpen(true);
    }, []);

    const chooseFile = useCallback(() => {
        setError("");
        fileInputRef.current?.click();
    }, []);

    const handleFileSelected = useCallback(async (event) => {
        const selected = event.target.files?.[0];
        event.target.value = "";
        if (!selected) return;

        setPreparingFile(true);
        setDraft("");
        setFileDraft(null);
        setComposerOpen(true);
        setError("");
        setNotice("");
        try {
            const prepared = await prepareClipboardFile(selected);
            setFileDraft(prepared);
            setNotice("File added. Save it to sync it with your other devices.");
        } catch (fileError) {
            setError(fileError instanceof Error ? fileError.message : "Could not add this file.");
        } finally {
            setPreparingFile(false);
        }
    }, []);

    const handlePagePaste = useCallback(async (event) => {
        const clipboardItems = Array.from(event.clipboardData?.items || []);
        const pastedFile = Array.from(event.clipboardData?.files || []).find((file) => file instanceof File)
            || clipboardItems.find((item) => item.kind === "file")?.getAsFile?.();

        if (pastedFile) {
            event.preventDefault();
            if (preparingFile) return;
            setPreparingFile(true);
            setDraft("");
            setFileDraft(null);
            setComposerOpen(true);
            setError("");
            setNotice("");
            try {
                const prepared = await prepareClipboardFile(pastedFile);
                setFileDraft(prepared);
                setNotice("File pasted. Save it to sync it with your other devices.");
            } catch (pasteError) {
                setError(pasteError instanceof Error ? pasteError.message : "Could not paste this file.");
            } finally {
                setPreparingFile(false);
            }
            return;
        }

        if (composerOpen) return;
        const target = event.target;
        if (target instanceof Element && target.closest("input, textarea, select, [contenteditable='true']")) return;

        const pastedText = event.clipboardData?.getData("text/plain");
        if (!pastedText) return;

        event.preventDefault();
        setDraft(pastedText);
        setFileDraft(null);
        setError("");
        setNotice("");
        setComposerOpen(true);
    }, [composerOpen, preparingFile]);

    const saveClip = useCallback(async (event) => {
        event.preventDefault();
        const token = getToken();
        if (!token) {
            navigate("/login", {replace: true});
            return;
        }
        if (!fileDraft && !draft.trim()) {
            setError("Paste or type text, add a file, or write some text before saving.");
            textareaRef.current?.focus();
            return;
        }
        setSaving(true);
        setError("");
        setNotice("");

        try {
            // A near-10-MB file becomes a larger base64 JSON body. In Colab
            // deployments send that body directly through the current Quick
            // Tunnel, avoiding the stable Vercel proxy's request-body limits.
            const clipboardApiUrl = fileDraft ? await getDirectUploadApiUrl() : API_URL;
            const response = await fetch(clipboardApiUrl + "/auth/clipboard", {
                method: "POST",
                headers: {
                    Authorization: "Bearer " + token,
                    "Content-Type": "application/json",
                    Accept: "application/json",
                },
                cache: "no-store",
                body: JSON.stringify(fileDraft
                    ? {file_data: fileDraft.dataUrl, mime_type: fileDraft.mimeType, name: fileDraft.name}
                    : {content: draft}),
            });
            const payload = await response.json().catch(() => null);

            if (response.status === 401) {
                endAuthSession(token);
                navigate("/login", {replace: true});
                return;
            }
            if (!response.ok) {
                throw new Error(payload?.detail || payload?.message || "Could not save clipboard entry (HTTP " + response.status + ").");
            }

            const nextItems = [payload, ...items];
            setItems(nextItems);
            await writeClipboardCache(token, nextItems);
            setComposerOpen(false);
            setDraft("");
            setFileDraft(null);
            setNotice(fileDraft
                ? "File saved. It is now available anywhere you sign in."
                : "Text saved. It is now available anywhere you sign in.");
        } catch (saveError) {
            setError(saveError instanceof Error ? saveError.message : "Could not save this clipboard entry.");
        } finally {
            setSaving(false);
        }
    }, [draft, fileDraft, navigate, items]);

    const downloadClip = useCallback((item) => {
        try {
            const blob = clipboardDataToBlob(getClipboardItemData(item), getClipboardItemMimeType(item));
            const url = URL.createObjectURL(blob);
            const anchor = document.createElement("a");
            anchor.href = url;
            anchor.download = item.name || "clipboard-file";
            anchor.style.display = "none";
            document.body.appendChild(anchor);
            anchor.click();
            anchor.remove();
            window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
            setNotice("File download started.");
        } catch (downloadError) {
            setError(downloadError instanceof Error ? downloadError.message : "Could not download this clipboard file.");
        }
    }, []);

    const copyClip = useCallback(async (item) => {
        try {
            const mimeType = getClipboardItemMimeType(item);
            const isImage = item.type === "image"
                || (item.type === "file" && CLIPBOARD_IMAGE_TYPES.has(mimeType));
            if (isImage) {
                const imageItem = item.type === "image"
                    ? item
                    : {...item, type: "image", image_data: item.file_data};
                await copyImageToClipboard(imageItem);
            } else if (item.type === "file") {
                downloadClip(item);
                return;
            } else {
                await copyTextToClipboard(item.content);
            }
            setCopiedId(item.id);
            setNotice(isImage ? "Image copied to this device's clipboard." : "Text copied to this device's clipboard.");
            if (feedbackTimerRef.current !== null) window.clearTimeout(feedbackTimerRef.current);
            feedbackTimerRef.current = window.setTimeout(() => setCopiedId(null), 1800);
        } catch (copyError) {
            setError(copyError instanceof Error ? copyError.message : "Could not copy this clipboard entry.");
        }
    }, [downloadClip]);

    const deleteClip = useCallback(async (item) => {
        const token = getToken();
        if (!token) {
            navigate("/login", {replace: true});
            return;
        }

        setDeletingId(item.id);
        setError("");
        setNotice("");
        try {
            const response = await fetch(API_URL + "/auth/clipboard/" + encodeURIComponent(item.id), {
                method: "DELETE",
                headers: {Authorization: "Bearer " + token, Accept: "application/json"},
            });
            const payload = await response.json().catch(() => null);

            if (response.status === 401) {
                endAuthSession(token);
                navigate("/login", {replace: true});
                return;
            }
            if (!response.ok) {
                throw new Error(payload?.detail || payload?.message || "Could not delete clipboard entry (HTTP " + response.status + ").");
            }

            const nextItems = items.filter((entry) => entry.id !== item.id);
            setItems(nextItems);
            await writeClipboardCache(token, nextItems);
            setNotice("Clipboard entry deleted.");
        } catch (deleteError) {
            setError(deleteError instanceof Error ? deleteError.message : "Could not delete this clipboard entry.");
        } finally {
            setDeletingId(null);
        }
    }, [items, navigate]);

    return <div className="clipboard-page min-h-screen" onPaste={handlePagePaste}>
        <input
            ref={fileInputRef}
            type="file"
            className="hidden"
            onChange={handleFileSelected}
            aria-label="Choose a clipboard file"
        />
        <header className="clipboard-topbar sticky top-0 z-40 flex min-h-14 items-center justify-between gap-3 border-b px-4 py-2.5 sm:px-6">
            <div className="flex min-w-0 items-center gap-3">
                <button type="button" onClick={() => navigate("/home")}
                        className="clipboard-icon-button" aria-label="Back to files" title="Back to files">
                    <span className="material-symbols-outlined" aria-hidden="true">arrow_back</span>
                </button>
                <div className="flex min-w-0 items-center gap-2.5">
                    <div className="clipboard-brand-icon flex h-9 w-9 shrink-0 items-center justify-center rounded-lg">
                        <span className="material-symbols-outlined text-[20px]" aria-hidden="true">content_paste</span>
                    </div>
                    <div className="min-w-0">
                        <h1 className="truncate text-sm font-semibold">Cross-device clipboard</h1>
                        <p className="clipboard-muted hidden text-[11px] sm:block">Text and files under 10 MB, wherever you sign in</p>
                    </div>
                </div>
            </div>
            <div className="flex shrink-0 items-center gap-2">
                <button type="button" onClick={() => void loadClipboard({quiet: true})}
                        className="clipboard-icon-button" aria-label="Refresh clipboard" title="Refresh clipboard"
                        disabled={refreshing || loading}>
                    <span className={"material-symbols-outlined text-[19px]" + (refreshing ? " animate-spin" : "")} aria-hidden="true">refresh</span>
                </button>
                <ThemeToggle/>
            </div>
        </header>

        <main className="clipboard-main mx-auto w-full max-w-5xl px-4 py-7 sm:px-6 sm:py-10">
            <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
                <div>
                    <p className="clipboard-eyebrow mb-2">PERSONAL WORKSPACE</p>
                    <h2 className="text-2xl font-semibold tracking-tight sm:text-3xl">Your clipboard</h2>
                    <p className="clipboard-muted mt-2 max-w-xl text-sm leading-6">
                        Save text or any file under 10 MB here, then pick it up from another device using the same account.
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <button type="button" onClick={chooseFile} className="clipboard-secondary-button">
                        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">upload_file</span>
                        Add file
                    </button>
                    <button type="button" onClick={openComposer} className="clipboard-primary-button">
                        <span className="material-symbols-outlined text-[19px]" aria-hidden="true">edit_note</span>
                        Write text
                    </button>
                </div>
            </div>

            <div className="clipboard-hint mb-6 flex items-start gap-3 rounded-xl border px-4 py-3.5">
                <span className="material-symbols-outlined mt-0.5 text-[20px]" aria-hidden="true">sync</span>
                <div>
                    <p className="text-xs font-semibold">Synced to your account</p>
                    <p className="clipboard-muted mt-1 text-xs leading-5">
                        Press Ctrl+V to paste copied text or any file. You can also choose Add file. Files must be strictly smaller than 10 MB. Images, audio, and PDFs can be previewed here.
                    </p>
                </div>
            </div>

            {notice && <div role="status" className="clipboard-notice mb-4 rounded-lg px-3 py-2.5 text-xs">{notice}</div>}
            {error && <div role="alert" className="clipboard-error mb-4 rounded-lg px-3 py-2.5 text-xs">{error}</div>}

            {composerOpen && <form onSubmit={saveClip} className="clipboard-composer mb-6 overflow-hidden rounded-xl border">
                <div className="clipboard-card-heading flex items-center justify-between gap-3 border-b px-4 py-3">
                    <div className="flex min-w-0 items-center gap-2">
                        <span className="material-symbols-outlined clipboard-accent" aria-hidden="true">{fileDraft ? "attach_file" : "edit_note"}</span>
                        <h3 className="text-sm font-semibold">{fileDraft ? "New clipboard file" : "New clipboard text"}</h3>
                    </div>
                    <span className="clipboard-muted text-[10px] tabular-nums">
                        {fileDraft ? "File ready" : preparingFile ? "Preparing file…" : `${draft.length.toLocaleString()} characters`}
                    </span>
                </div>
                <div className="p-4">
                    {fileDraft && <div className="clipboard-image-draft mb-4 flex flex-wrap items-start gap-3 rounded-lg border p-3">
                        {fileDraft.mimeType.startsWith("image/") && <img src={fileDraft.dataUrl} alt={fileDraft.name} className="clipboard-image-draft-preview"/>}
                        {!fileDraft.mimeType.startsWith("image/") && <div className="clipboard-empty-icon flex h-20 w-20 shrink-0 items-center justify-center rounded-lg">
                            <span className="material-symbols-outlined text-[34px]" aria-hidden="true">{fileDraft.mimeType === "application/pdf" ? "picture_as_pdf" : fileDraft.mimeType.startsWith("audio/") ? "audio_file" : "draft"}</span>
                        </div>}
                        <div className="min-w-0 flex-1">
                            <p className="truncate text-xs font-semibold">{fileDraft.name}</p>
                            <p className="clipboard-muted mt-1 text-[11px]">{(fileDraft.size / 1024).toFixed(0)} KB · {fileDraft.mimeType}</p>
                            <button type="button" onClick={() => setFileDraft(null)} disabled={saving}
                                className="clipboard-secondary-button mt-2">Remove file</button>
                        </div>
                    </div>}
                    {!fileDraft && <textarea
                        ref={textareaRef}
                        autoFocus
                        value={draft}
                        onChange={(event) => setDraft(event.target.value)}
                        onKeyDown={(event) => {
                            if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
                                event.preventDefault();
                                event.currentTarget.form?.requestSubmit();
                            }
                        }}
                        rows={7}
                        wrap="off"
                        placeholder="Paste or type your text here…"
                        aria-label="Clipboard text"
                        className="clipboard-textarea w-full resize-y rounded-lg border px-3 py-3 text-sm leading-6 outline-none"
                    />}
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
                        <div className="flex flex-wrap items-center gap-2">
                            <p className="clipboard-muted text-[11px] mr-2">
                                {preparingFile ? "Preparing file…" : "Ctrl+Enter to save"}
                            </p>
                            <button type="button" onClick={chooseFile} disabled={saving || preparingFile}
                                    className="clipboard-secondary-button">Add file</button>
                        </div>
                        <div className="flex items-center gap-2">
                            <button type="button" onClick={() => {setComposerOpen(false); setDraft(""); setFileDraft(null); setError("");}}
                                    disabled={saving || preparingFile} className="clipboard-secondary-button">Cancel</button>
                            <button type="submit" disabled={saving || preparingFile || (!fileDraft && !draft.trim())} className="clipboard-primary-button">
                                <span className="material-symbols-outlined text-[17px]" aria-hidden="true">{saving ? "progress_activity" : "save"}</span>
                                {saving ? "Saving…" : fileDraft ? "Save file" : "Save text"}
                            </button>
                        </div>
                    </div>
                </div>
            </form>}

            <div className="mb-3 flex items-center justify-between gap-3">
                <h3 className="text-sm font-semibold">Saved entries</h3>
                <span className="clipboard-muted text-[11px]">{items.length.toLocaleString()} {items.length === 1 ? "entry" : "entries"}</span>
            </div>

            {loading ? (
                <div className="clipboard-empty-state rounded-xl border px-5 py-12 text-center">
                    <span className="material-symbols-outlined mb-3 animate-spin text-[28px]" aria-hidden="true">progress_activity</span>
                    <p className="text-sm font-medium">Loading your clipboard…</p>
                </div>
            ) : items.length === 0 ? (
                <div className="clipboard-empty-state rounded-xl border px-5 py-14 text-center">
                    <div className="clipboard-empty-icon mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-2xl">
                        <span className="material-symbols-outlined text-[28px]" aria-hidden="true">content_paste</span>
                    </div>
                    <p className="text-sm font-semibold">Your clipboard is empty</p>
                    <p className="clipboard-muted mx-auto mt-2 max-w-md text-xs leading-5">
                        Paste text or a file with Ctrl+V, choose Add file, or write text. Files must be strictly smaller than 10 MB.
                    </p>
                    <button type="button" onClick={openComposer} className="clipboard-secondary-button mt-5">
                        <span className="material-symbols-outlined text-[17px]" aria-hidden="true">add</span>
                        Add your first clip
                    </button>
                </div>
            ) : (
                <div className="space-y-3">
                    {items.map((item) => {
                        const isFile = item.type === "file" || item.type === "image";
                        const mimeType = getClipboardItemMimeType(item);
                        const image = isClipboardImage(item);
                        const previewable = isClipboardPreviewable(item);
                        const dataUrl = getClipboardItemData(item);
                        const imageCanCopy = image && CLIPBOARD_IMAGE_TYPES.has(mimeType);
                        return <article key={item.id} className="clipboard-entry overflow-hidden rounded-xl border">
                            <div className="clipboard-card-heading flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2.5">
                                <div className="flex min-w-0 items-center gap-2">
                                    <span className="material-symbols-outlined clipboard-accent text-[18px]" aria-hidden="true">
                                        {image ? "image" : mimeType === "application/pdf" ? "picture_as_pdf" : mimeType.startsWith("audio/") ? "audio_file" : isFile ? "attach_file" : "description"}
                                    </span>
                                    <div className="min-w-0">
                                        <p className="clipboard-muted text-[11px]">{formatCreatedAt(item.created_at)}</p>
                                        {isFile && <p className="truncate text-xs font-medium">{item.name || "Clipboard file"}</p>}
                                    </div>
                                </div>
                                <div className="flex items-center gap-2">
                                    {previewable && <button type="button" onClick={() => setPreviewItem(item)}
                                            className="clipboard-entry-copy" aria-label={"Preview " + (item.name || "clipboard item")}>
                                        <span className="material-symbols-outlined text-[16px]" aria-hidden="true">visibility</span>
                                        <span>Preview</span>
                                    </button>}
                                    {isFile && <button type="button" onClick={() => downloadClip(item)}
                                            className="clipboard-entry-copy" aria-label={"Download " + (item.name || "clipboard file")}>
                                        <span className="material-symbols-outlined text-[16px]" aria-hidden="true">download</span>
                                        <span>Download</span>
                                    </button>}
                                    {(item.type === "text" || imageCanCopy || item.type === "image") && <button type="button" onClick={() => void copyClip(item)}
                                            className="clipboard-entry-copy"
                                            aria-label={image ? "Copy image to device clipboard" : "Copy entire text"}
                                            title={image ? "Copy image" : "Copy entire text"}>
                                        <span className="material-symbols-outlined text-[16px]" aria-hidden="true">{copiedId === item.id ? "check" : "content_copy"}</span>
                                        <span>{copiedId === item.id ? "Copied" : image ? "Copy image" : "Copy"}</span>
                                    </button>}
                                    <button type="button" onClick={() => void deleteClip(item)}
                                            disabled={deletingId === item.id}
                                            className="clipboard-entry-delete" aria-label="Delete clipboard entry" title="Delete entry">
                                        <span className="material-symbols-outlined text-[17px]" aria-hidden="true">{deletingId === item.id ? "progress_activity" : "delete"}</span>
                                        <span className="hidden sm:inline">{deletingId === item.id ? "Deleting…" : "Delete"}</span>
                                    </button>
                                </div>
                            </div>
                            {item.type === "text"
                                ? <pre className="clipboard-entry-content whitespace-pre px-4 py-4 text-sm leading-6">{item.content}</pre>
                                : image && dataUrl
                                    ? <div className="clipboard-image-preview px-4 py-3">
                                        <button type="button" onClick={() => setPreviewItem(item)}
                                                className="inline-block cursor-zoom-in rounded-lg text-left outline-none focus-visible:ring-2 focus-visible:ring-[#3ecf8e] focus-visible:ring-offset-2"
                                                aria-haspopup="dialog" aria-label={"Open image preview: " + (item.name || "Saved image")}>
                                            <img src={dataUrl} alt={item.name || "Saved clipboard image"} loading="lazy"/>
                                        </button>
                                        <p className="clipboard-muted mt-2 text-[10px]">{item.name || "Clipboard image"} · {((item.size || 0) / 1024).toFixed(0)} KB</p>
                                    </div>
                                    : <div className="clipboard-image-preview flex flex-wrap items-center gap-3 px-4 py-4">
                                        <span className="clipboard-empty-icon flex h-12 w-12 shrink-0 items-center justify-center rounded-lg">
                                            <span className="material-symbols-outlined text-[24px]" aria-hidden="true">{mimeType === "application/pdf" ? "picture_as_pdf" : mimeType.startsWith("audio/") ? "audio_file" : "attach_file"}</span>
                                        </span>
                                        <div className="min-w-0 flex-1">
                                            <p className="truncate text-xs font-medium">{item.name || "Clipboard file"}</p>
                                            <p className="clipboard-muted mt-1 text-[10px]">{((item.size || 0) / 1024).toFixed(0)} KB · {mimeType || "Unknown file type"}</p>
                                        </div>
                                    </div>}
                        </article>;
                    })}
                </div>
            )}
        </main>

        {previewItem && previewUrl && (
            <div className="fixed inset-0 z-[100] flex items-center justify-center p-3 sm:p-6">
                <button
                    type="button"
                    onClick={() => setPreviewItem(null)}
                    className="absolute inset-0 cursor-zoom-out bg-black/85 backdrop-blur-sm"
                    aria-label="Close clipboard preview"
                />
                <section
                    role="dialog"
                    aria-modal="true"
                    aria-label={previewItem.name || "Clipboard preview"}
                    className="relative z-10 flex h-[min(88vh,900px)] w-[min(96vw,1100px)] max-w-full flex-col overflow-hidden rounded-xl border border-white/15 bg-[#111713] shadow-2xl"
                >
                    <header className="flex shrink-0 items-center justify-between gap-3 border-b border-white/10 px-4 py-3">
                        <div className="min-w-0">
                            <p className="truncate text-sm font-semibold text-white">{previewItem.name || "Clipboard preview"}</p>
                            <p className="mt-0.5 truncate text-[10px] text-white/50">{getClipboardItemMimeType(previewItem)}</p>
                        </div>
                        <button
                            type="button"
                            onClick={() => setPreviewItem(null)}
                            className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full border border-white/20 bg-white/10 text-white transition hover:bg-white/20"
                            aria-label="Close preview"
                            title="Close preview"
                        >
                            <span className="material-symbols-outlined" aria-hidden="true">close</span>
                        </button>
                    </header>
                    <div className="min-h-0 flex-1 overflow-hidden bg-[#090d0b]">
                        {isClipboardImage(previewItem) ? (
                            <div className="flex h-full items-center justify-center overflow-auto p-3">
                                <img src={previewUrl} alt={previewItem.name || "Clipboard image"}
                                     className="block max-h-full max-w-full object-contain"/>
                            </div>
                        ) : getClipboardItemMimeType(previewItem) === "application/pdf" ? (
                            <PDFDocumentViewer streamUrl={previewUrl} fileName={previewItem.name}/>
                        ) : getClipboardItemMimeType(previewItem).startsWith("audio/") ? (
                            <div className="flex h-full flex-col items-center justify-center gap-6 p-6">
                                <span className="material-symbols-outlined text-7xl text-[#3ecf8e]" aria-hidden="true">audio_file</span>
                                <p className="max-w-full truncate text-sm font-medium text-white">{previewItem.name}</p>
                                <audio controls preload="metadata" src={previewUrl} className="w-full max-w-2xl"/>
                            </div>
                        ) : <div className="flex h-full items-center justify-center p-6 text-sm text-white/60">Preview is not supported for this file type.</div>}
                    </div>
                </section>
            </div>
        )}
    </div>;
}
