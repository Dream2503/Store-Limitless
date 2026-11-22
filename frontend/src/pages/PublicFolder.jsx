import {useEffect, useMemo, useState} from "react";
import {Link, useParams} from "react-router-dom";
import {API_URL} from "../api.js";
import {ThemeToggle} from "../ThemeContext.jsx";

function formatBytes(value) {
    const bytes = Math.max(0, Number(value) || 0);
    if (bytes < 1024) return `${bytes} B`;
    const units = ["KB", "MB", "GB", "TB"];
    let size = bytes / 1024;
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) {
        size /= 1024;
        unit += 1;
    }
    return `${size.toFixed(size >= 10 ? 1 : 2)} ${units[unit]}`;
}

function formatDate(value) {
    if (!value) return "Unknown";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "Unknown" : date.toLocaleString();
}

/**
 * Read-only public browser for a shared folder and every active descendant.
 * No account token is read or sent by this page.
 */
export default function PublicFolder() {
    const {shareId = ""} = useParams();
    const [manifest, setManifest] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [query, setQuery] = useState("");

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setError("");
        setManifest(null);

        fetch(`${API_URL}/public/folder/${encodeURIComponent(shareId)}`, {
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

    const normalizedQuery = query.trim().toLocaleLowerCase();
    const visibleFolders = useMemo(() => {
        const folders = Array.isArray(manifest?.folders) ? manifest.folders : [];
        if (!normalizedQuery) return folders;
        return folders.filter((folder) =>
            `${folder.name} ${folder.path}`.toLocaleLowerCase().includes(normalizedQuery)
        );
    }, [manifest, normalizedQuery]);

    const visibleFiles = useMemo(() => {
        const files = Array.isArray(manifest?.files) ? manifest.files : [];
        if (!normalizedQuery) return files;
        return files.filter((file) =>
            `${file.name} ${file.folder_path || ""}`.toLocaleLowerCase().includes(normalizedQuery)
        );
    }, [manifest, normalizedQuery]);

    const totalBytes = useMemo(() =>
        (manifest?.files || []).reduce((total, file) => total + Math.max(0, Number(file.size) || 0), 0),
    [manifest]);
    const zipDownloadUrl = manifest
        ? `${API_URL}/public/download-zip/folder/${encodeURIComponent(shareId)}?${new URLSearchParams({
            filename: `${manifest.folder?.name || "shared-folder"}.zip`,
        }).toString()}`
        : "";

    return (
        <div className="min-h-screen bg-[#111713] text-[#e8f0eb]" style={{fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"}}>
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

            <main className="mx-auto max-w-6xl px-4 py-8 sm:px-6 sm:py-10">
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
                                    <h1 className="mt-1 break-words text-2xl font-semibold text-white sm:text-3xl">{manifest.folder?.name || "Shared folder"}</h1>
                                    <p className="mt-2 text-xs text-[#91a396]">Read-only access · Updated {formatDate(manifest.folder?.modified_at)}</p>
                                </div>
                                <div className="grid grid-cols-3 gap-2 sm:min-w-[300px]">
                                    <div className="rounded-lg border border-[#34483a] bg-black/15 px-3 py-2.5">
                                        <p className="text-[10px] text-[#91a396]">Files</p>
                                        <p className="mt-1 text-lg font-semibold tabular-nums text-white">{manifest.files?.length || 0}</p>
                                    </div>
                                    <div className="rounded-lg border border-[#34483a] bg-black/15 px-3 py-2.5">
                                        <p className="text-[10px] text-[#91a396]">Folders</p>
                                        <p className="mt-1 text-lg font-semibold tabular-nums text-white">{manifest.folders?.length || 0}</p>
                                    </div>
                                    <div className="rounded-lg border border-[#34483a] bg-black/15 px-3 py-2.5">
                                        <p className="text-[10px] text-[#91a396]">Total size</p>
                                        <p className="mt-1 truncate text-lg font-semibold tabular-nums text-white" title={formatBytes(totalBytes)}>{formatBytes(totalBytes)}</p>
                                    </div>
                                </div>
                            </div>
                        </section>

                        <div className="mt-7 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                            <div>
                                <h2 className="text-base font-semibold text-white">Contents</h2>
                                <p className="mt-1 text-xs text-[#91a396]">Every active file in this folder, including nested folders.</p>
                            </div>
                            <div className="flex w-full flex-col gap-2 sm:w-auto sm:flex-row sm:items-center">
                                <label className="relative block w-full sm:w-64">
                                    <span className="material-symbols-outlined absolute left-3 top-1/2 -translate-y-1/2 text-[18px] text-[#718477]" aria-hidden="true">search</span>
                                    <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search contents…" aria-label="Search shared folder contents" className="h-10 w-full rounded-lg border border-[#34483a] bg-[#0c110e] pl-9 pr-3 text-sm text-white outline-none placeholder:text-[#718477] focus:border-[#3ecf8e]"/>
                                </label>
                                <a href={zipDownloadUrl} className="inline-flex h-10 shrink-0 items-center justify-center gap-2 rounded-lg border border-[#2e8058] bg-[#17643d] px-4 text-sm font-semibold text-white transition-colors hover:bg-[#1d794a]" aria-label="Download this folder as a ZIP archive">
                                    <span className="material-symbols-outlined text-[18px]" aria-hidden="true">folder_zip</span>
                                    Download ZIP
                                </a>
                            </div>
                        </div>

                        {visibleFolders.length > 0 && (
                            <section className="mt-5">
                                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wider text-[#91a396]">Folders</h3>
                                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                                    {visibleFolders.map((folder) => (
                                        <Link key={folder.share_id} to={`/f/${encodeURIComponent(folder.share_id)}`} className="flex min-w-0 items-center gap-3 rounded-xl border border-[#293b30] bg-[#172019] p-4 transition-colors hover:border-[#3ecf8e]/50 hover:bg-[#1b2a20]">
                                            <span className="material-symbols-outlined text-2xl text-[#3ecf8e]" aria-hidden="true">folder</span>
                                            <span className="min-w-0 flex-1">
                                                <span className="block truncate text-sm font-medium text-white">{folder.name}</span>
                                                <span className="mt-1 block truncate text-[11px] text-[#91a396]">{folder.path}</span>
                                            </span>
                                            <span className="material-symbols-outlined text-[18px] text-[#718477]" aria-hidden="true">chevron_right</span>
                                        </Link>
                                    ))}
                                </div>
                            </section>
                        )}

                        <section className="mt-7 overflow-hidden rounded-xl border border-[#293b30] bg-[#151d18]">
                            <div className="hidden grid-cols-[minmax(0,1fr)_minmax(130px,0.8fr)_100px_160px_90px] gap-3 border-b border-[#293b30] bg-[#19231c] px-4 py-3 text-[10px] font-semibold uppercase tracking-wider text-[#91a396] md:grid">
                                <span>Name</span><span>Folder</span><span>Size</span><span>Modified</span><span className="text-right">Action</span>
                            </div>
                            {visibleFiles.length ? visibleFiles.map((file) => (
                                <div key={file.share_id} className="grid grid-cols-1 gap-2 border-b border-[#29362e] px-4 py-3 last:border-b-0 md:grid-cols-[minmax(0,1fr)_minmax(130px,0.8fr)_100px_160px_90px] md:items-center md:gap-3">
                                    <Link to={`/s/${encodeURIComponent(file.share_id)}`} className="flex min-w-0 items-center gap-2.5 text-sm text-[#e8f0eb] hover:text-[#83e3b5]">
                                        <span className="material-symbols-outlined shrink-0 text-[19px] text-[#8ca296]" aria-hidden="true">draft</span>
                                        <span className="min-w-0 break-words">{file.name}</span>
                                    </Link>
                                    <span className="truncate text-xs text-[#91a396]" title={file.folder_path || manifest.folder?.name}>{file.folder_path || "Root folder"}</span>
                                    <span className="text-xs tabular-nums text-[#c6d2ca]">{formatBytes(file.size)}</span>
                                    <span className="text-xs text-[#91a396]">{formatDate(file.modified_at)}</span>
                                    <div className="flex justify-end">
                                        <a href={`${API_URL}/public/download/${encodeURIComponent(file.share_id)}`} className="inline-flex items-center gap-1.5 rounded-md border border-[#345d43] bg-[#17643d]/30 px-3 py-1.5 text-xs font-medium text-[#b8f0d1] transition-colors hover:bg-[#17643d]/55" aria-label={`Download ${file.name}`}>
                                            <span className="material-symbols-outlined text-[16px]" aria-hidden="true">download</span>
                                            Download
                                        </a>
                                    </div>
                                </div>
                            )) : (
                                <div className="px-4 py-14 text-center text-sm text-[#91a396]">
                                    {normalizedQuery ? "No matching files or folders." : "This folder does not contain any active files."}
                                </div>
                            )}
                        </section>
                        <p className="mt-4 text-center text-[11px] text-[#718477]">Shared publicly by StoreLimitless · Viewing only</p>
                    </>
                ) : null}
            </main>
        </div>
    );
}
