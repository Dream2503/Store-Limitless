import {useModalBack} from "../../../useModalBack.js";
import {useEffect, useRef, useState} from "react";
import {API_URL} from "../../../api.js";
import {getToken, formatFileSize} from "../utils.js";

const MODES = [
    ["all", "All files"], ["favorites", "Favorites"], ["recent", "Recent"], ["continue", "Continue where you left off"],
    ["tagged", "Tagged"], ["videos", "Videos"], ["music", "Music"], ["photos", "Photos"],
];

function resumeDescription(item) {
    const seconds = Number(item.position_seconds);
    const duration = Number(item.duration_seconds);
    if (Number.isFinite(seconds) && Number.isFinite(duration) && duration > 0 && seconds > 0) {
        const time = value => {
            const total = Math.max(0, Math.floor(value));
            const hours = Math.floor(total / 3600);
            const minutes = Math.floor(total / 60) % 60;
            const rest = total % 60;
            return hours ? `${hours}:${String(minutes).padStart(2,"0")}:${String(rest).padStart(2,"0")}`
                : `${minutes}:${String(rest).padStart(2,"0")}`;
        };
        return `${time(seconds)} of ${time(duration)}`;
    }
    const state = item.resume_state && typeof item.resume_state === "object" ? item.resume_state : null;
    if (!state) return "";
    if (state.kind === "pdf") return `Page ${state.page || 1}${state.page_count ? ` of ${state.page_count}` : ""}`;
    if (state.kind === "office" && state.unit === "slide") return `Slide ${state.slide || 1}${state.slide_count ? ` of ${state.slide_count}` : ""}`;
    if (state.kind === "office" && state.unit === "document") return `Document · ${Math.round(100 * (Number(state.scroll_ratio) || 0))}%`;
    if (state.kind === "text") return `Line ${state.line || 1}${state.line_count ? ` of ${state.line_count}` : ""}`;
    if (state.kind === "markdown") return `Markdown · ${Math.round(100 * (Number(state.scroll_ratio) || 0))}%`;
    if (state.kind === "image") return `Image · ${Math.round(100 * (Number(state.zoom) || 1))}% zoom`;
    return "Resume available";
}

function resumePercent(item) {
    const seconds = Number(item.position_seconds);
    const duration = Number(item.duration_seconds);
    if (Number.isFinite(seconds) && Number.isFinite(duration) && duration > 0) {
        return Math.max(0, Math.min(100, 100 * seconds / duration));
    }
    const state = item.resume_state && typeof item.resume_state === "object" ? item.resume_state : null;
    if (!state) return null;
    if (state.kind === "pdf" && Number(state.page_count) > 1) {
        return Math.max(0, Math.min(100, 100 * (Number(state.page) - 1) / (Number(state.page_count) - 1)));
    }
    if (state.kind === "office" && state.unit === "slide" && Number(state.slide_count) > 1) {
        return Math.max(0, Math.min(100, 100 * ((Number(state.slide) - 1) + (Number(state.offset) || 0)) / (Number(state.slide_count) - 1)));
    }
    if (state.kind === "office" && state.unit === "document") return Math.max(0, Math.min(100, 100 * (Number(state.scroll_ratio) || 0)));
    if (state.kind === "text" && Number(state.line_count) > 1) {
        return Math.max(0, Math.min(100, 100 * (Number(state.line) - 1) / (Number(state.line_count) - 1)));
    }
    if (state.kind === "markdown") return Math.max(0, Math.min(100, 100 * (Number(state.scroll_ratio) || 0)));
    return null;
}

export async function updateFileActivity(fileId, patch, token = getToken()) {
    if (!token || token !== getToken()) throw new Error("Sign in again.");
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 10000);
    try {
        const response = await fetch(API_URL + "/auth/library/file/" + encodeURIComponent(fileId), {
            method: "PATCH", headers: {Authorization: "Bearer " + token, "Content-Type": "application/json"},
            body: JSON.stringify(patch), cache: "no-store", signal: controller.signal, keepalive: true,
        });
        if (!response.ok) {
            const error = await response.json().catch(() => ({}));
            throw new Error(typeof error.detail === "string" ? error.detail : "Could not save file activity (HTTP " + response.status + ").");
        }
        return await response.json();
    } finally {
        window.clearTimeout(timeout);
    }
}

// A closing viewer may still be writing when the same file is opened again.
// Serialize writes per login/file and wait for them before reading the resume point.
const playbackWrites = new Map();
const playbackKey = (fileId, token) => JSON.stringify([token, String(fileId)]);

export function queuePlaybackCheckpoint(fileId, patch, token) {
    const key = playbackKey(fileId, token);
    const previous = playbackWrites.get(key) || Promise.resolve();
    const next = previous.catch(() => {}).then(() => updateFileActivity(fileId, patch, token));
    playbackWrites.set(key, next);
    const release = () => { if (playbackWrites.get(key) === next) playbackWrites.delete(key); };
    next.then(release, release);
    return next;
}

export async function waitForPlaybackCheckpoint(fileId, token) {
    const key = playbackKey(fileId, token);
    while (playbackWrites.has(key)) {
        const pending = playbackWrites.get(key);
        await pending.catch(() => {});
        if (playbackWrites.get(key) === pending) playbackWrites.delete(key);
    }
}

export default function LibraryModal({onClose, onOpen}) {
    const [mode, setMode] = useState("favorites");
    const [search, setSearch] = useState("");
    const [page, setPage] = useState(0);
    const [items, setItems] = useState([]);
    const [more, setMore] = useState(false);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [saveError, setSaveError] = useState("");
    const [refresh, setRefresh] = useState(0);
    const [editing, setEditing] = useState(null);
    const [tags, setTags] = useState("");
    const [saving, setSaving] = useState(false);
    useModalBack(true, () => { if (!saving) onClose(); }, 240, true);
    useModalBack(editing !== null, () => { if (!saving) setEditing(null); }, 241, true);
    const busy = useRef(false);
    const scrollRef = useRef(null);
    const loadMoreRef = useRef(null);
    const videos = mode === "videos";

    useEffect(() => {
        const controller = new AbortController();
        const token = getToken();
        let offset = videos ? 0 : page * 50;
        let pending = false;
        let hasMore = true;
        let failed = false;
        let started = false;
        setLoading(true); setError(""); setSaveError(""); setItems([]); setMore(false);
        if (scrollRef.current) scrollRef.current.scrollTop = 0;

        const current = () => !controller.signal.aborted && token === getToken();
        const load = async (retry = false) => {
            if (!current() || pending || !hasMore || (failed && !retry)) return;
            pending = true;
            failed = false;
            started = true;
            setLoading(true); setError("");
            try {
                if (!token) throw new Error("Sign in to open your library.");
                const query = new URLSearchParams({mode, q: search, offset: String(offset), limit: "50"});
                const response = await fetch(API_URL + "/auth/library?" + query, {
                    headers: {Authorization: "Bearer " + token}, cache: "no-store", signal: controller.signal,
                });
                if (!response.ok) throw new Error("Could not load library (HTTP " + response.status + ").");
                const result = await response.json();
                if (!current()) return;
                if (!Array.isArray(result.items)) throw new Error("Invalid library response.");
                const batch = result.items;
                // Advance by server rows, not unique displayed rows, because
                // concurrent metadata changes can repeat an item between batches.
                hasMore = Boolean(result.has_more) && batch.length > 0;
                offset += batch.length;
                if (videos) {
                    setItems(previous => {
                        const merged = new Map(previous.map(item => [String(item.id), item]));
                        for (const item of batch) merged.set(String(item.id), item);
                        return Array.from(merged.values());
                    });
                } else setItems(batch);
                setMore(hasMore);
            } catch (err) {
                if (current()) {
                    failed = true;
                    setError(err.message || "Could not load library.");
                }
            } finally {
                pending = false;
                if (current()) setLoading(false);
            }
        };
        loadMoreRef.current = retry => {
            if (videos && started) void load(retry === true);
        };
        const timer = window.setTimeout(() => void load(), 180);
        return () => {
            window.clearTimeout(timer);
            controller.abort();
            loadMoreRef.current = null;
        };
    }, [mode, search, page, refresh, videos]);

    const loadNearBottom = () => {
        const list = scrollRef.current;
        if (videos && more && !loading && !error && list &&
            list.scrollHeight - list.scrollTop - list.clientHeight <= 240) {
            loadMoreRef.current?.();
        }
    };

    useEffect(() => {
        if (!videos || !more || loading || error) return;
        const list = scrollRef.current;
        if (!list) return;
        // Auto-fill a short viewport and recheck after resizing (rotation).
        const check = () => {
            if (list.scrollHeight - list.scrollTop - list.clientHeight <= 240) loadMoreRef.current?.();
        };
        check();
        const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(check) : null;
        observer?.observe(list);
        return () => observer?.disconnect();
    }, [videos, more, loading, error, items.length]);

    useEffect(() => {
        const key = event => { if (event.key === "Escape") { event.stopPropagation(); onClose(); } };
        window.addEventListener("keydown", key, true);
        return () => window.removeEventListener("keydown", key, true);
    }, [onClose]);

    async function save(id, patch) {
        if (busy.current) return;
        busy.current = true; setSaving(true); setSaveError("");
        try {
            const updated = await updateFileActivity(id, patch);
            setEditing(null);
            // A favorite or tag edit need not discard all loaded videos.
            // A tag edit during search may change membership, so refresh then.
            if (videos && !(patch.tags !== undefined && search.trim())) {
                setItems(previous => previous.map(item => String(item.id) === String(id) ? {...item, ...updated} : item));
            } else setRefresh(value => value + 1);
        } catch (err) { setSaveError(err.message || "Could not save file activity."); }
        finally { busy.current = false; setSaving(false); }
    }

    return <div className="fixed inset-0 z-[240] flex items-center justify-center bg-black/70 p-3" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
        <section role="dialog" aria-modal="true" aria-label="Personal library" className="flex max-h-[90dvh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border border-[#343434] bg-[#171717] text-[#fafafa] shadow-xl">
            <header className="flex items-center justify-between border-b border-[#343434] p-4">
                <h2 className="text-base font-semibold">Personal library</h2>
                <button type="button" onClick={onClose} aria-label="Close library" className="rounded p-1 hover:bg-white/10"><span className="material-symbols-outlined">close</span></button>
            </header>
            <div className="flex flex-wrap gap-1 p-3">
                {MODES.map(([id,label]) => <button type="button" key={id} onClick={() => {setMode(id); setPage(0); setEditing(null);}} aria-pressed={mode === id}
                    className={"rounded-md px-3 py-2 text-xs " + (mode === id ? "bg-[#17643d] text-white" : "bg-white/5 text-[#b4b4b4] hover:bg-white/10")}>{label}</button>)}
            </div>
            <div className="px-3 pb-3"><input aria-label="Search library" value={search} onChange={e => {setSearch(e.target.value); setPage(0);}} maxLength={200} placeholder="Search names or tags" className="w-full rounded-md border border-[#363636] bg-white/5 p-2 text-sm outline-none focus:border-[#3ecf8e]"/></div>
            {error && <div role="alert" className="px-4 pb-2 text-sm text-[#ff7278]">{error} <button type="button" className="underline" onClick={() => { if (videos && loadMoreRef.current) loadMoreRef.current(true); else setRefresh(v=>v+1); }}>Retry</button></div>}
            {saveError && <div role="alert" className="px-4 pb-2 text-sm text-[#ff7278]">{saveError}</div>}
            <div ref={scrollRef} onScroll={videos ? loadNearBottom : undefined} className="min-h-0 flex-1 overflow-y-auto px-3" aria-busy={loading}>
                {loading && (!videos || !items.length) ? <p className="p-6 text-center text-sm text-[#898989]">Loading library…</p> : !items.length ? <p className="p-6 text-center text-sm text-[#898989]">{error ? "Library unavailable." : "No matching files. Open a file to add it to Recent or mark it as a favorite."}</p> : items.map(item => <div key={item.id} className="border-b border-[#303030] py-2">
                    <div className="flex items-center gap-2">
                        <button type="button" className="min-w-0 flex-1 text-left hover:text-[#3ecf8e]" onClick={() => onOpen(item, mode === "continue")}>
                            <span className="block truncate text-sm font-medium" title={item.name}>{item.name}</span>
                            <span className="block truncate text-xs text-[#898989]">{item.directory} · {formatFileSize(Number(item.size || 0))}{item.description ? " · " + item.description : ""}{item.tags ? " · " + item.tags : ""}{mode === "continue" && resumeDescription(item) ? " · " + resumeDescription(item) : ""}</span>
                            {mode === "continue" && resumePercent(item) !== null && <span className="mt-1 block h-1 overflow-hidden rounded bg-white/10"><span className="block h-full bg-[#3ecf8e]" style={{width: resumePercent(item) + "%"}}/></span>}
                        </button>
                        <button type="button" aria-label={item.favorite ? "Remove favorite" : "Add favorite"} title={item.favorite ? "Remove favorite" : "Add favorite"} disabled={saving} onClick={() => void save(item.id, {favorite: !item.favorite})} className={"rounded p-2 hover:bg-white/10 " + (item.favorite ? "text-[#eec666]" : "text-[#aaa]")}><span className="material-symbols-outlined" style={{fontVariationSettings: "'FILL' " + (item.favorite ? 1 : 0)}}>star</span></button>
                        {(mode === "continue" || mode === "recent") && <button type="button" aria-label={mode === "continue" ? "Clear saved resume point" : "Remove from recent files"} title={mode === "continue" ? "Clear saved playback position" : "Remove from recent files"} disabled={saving} onClick={() => void save(item.id, mode === "continue" ? {clear_playback:true} : {clear_recent:true})} className="rounded p-2 text-[#aaa] hover:bg-white/10"><span className="material-symbols-outlined">close</span></button>}
                        <button type="button" aria-label="Edit tags" title="Edit tags" disabled={saving} onClick={() => {setEditing(item.id); setTags(item.tags || "");}} className="rounded p-2 text-[#aaa] hover:bg-white/10"><span className="material-symbols-outlined">sell</span></button>
                    </div>
                    {editing === item.id && <form className="mt-2 flex flex-wrap gap-2" onSubmit={e => {e.preventDefault(); void save(item.id,{tags});}}>
                        <input aria-label="Comma-separated tags" className="min-w-0 flex-1 rounded border border-[#444] bg-white/5 p-2 text-sm" maxLength={500} value={tags} onChange={e=>setTags(e.target.value)} placeholder="Tags separated by commas"/>
                        <button disabled={saving} type="submit" className="rounded bg-[#17643d] px-3 text-xs">Save</button>
                        <button type="button" onClick={()=>setEditing(null)} className="px-2 text-xs">Cancel</button>
                    </form>}
                </div>)}
                {videos && loading && items.length > 0 && <p role="status" className="p-3 text-center text-xs text-[#898989]">Loading more videos…</p>}
            </div>
            {videos ? <footer className="p-3 text-center text-xs text-[#aaa]">{items.length} {items.length === 1 ? "video" : "videos"}{more ? " loaded · Scroll for more" : ""}</footer> : <footer className="flex items-center justify-between p-3 text-xs text-[#aaa]">
                <button type="button" disabled={!page || loading} onClick={()=>setPage(v=>v-1)} className="rounded bg-white/5 px-3 py-2 disabled:opacity-30">Previous</button>
                <span>Page {page+1}</span>
                <button type="button" disabled={!more || loading} onClick={()=>setPage(v=>v+1)} className="rounded bg-white/5 px-3 py-2 disabled:opacity-30">Next</button>
            </footer>}
        </section>
    </div>;
}
