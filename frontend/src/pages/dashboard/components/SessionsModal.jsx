import {useModalBack} from "../../../useModalBack.js";
import {useEffect, useRef, useState} from "react";
import {API_URL} from "../../../api.js";
import {getToken} from "../utils.js";

function deviceLabel(agent) {
    const value = String(agent || "");
    if (!value) return "Unknown device (older login)";
    const os = /Android/i.test(value) ? "Android" : /iPhone|iPad/i.test(value) ? "iOS" : /Windows/i.test(value) ? "Windows" : /Macintosh|Mac OS/i.test(value) ? "macOS" : /Linux/i.test(value) ? "Linux" : "Other";
    const browser = /; wv\)|\bwv\b/i.test(value) ? "WebView" : /Edg\//i.test(value) ? "Edge" : /Firefox|FxiOS/i.test(value) ? "Firefox" : /Chrome|CriOS/i.test(value) ? "Chrome" : /Safari/i.test(value) ? "Safari" : "Client";
    return os + " · " + browser;
}

export default function SessionsModal({onClose}) {
    const [sessions, setSessions] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [refresh, setRefresh] = useState(0);
    const [confirmation, setConfirmation] = useState(null);
    const [saving, setSaving] = useState(false);
    useModalBack(true, () => { if (!saving) onClose(); }, 240, true);
    useModalBack(Boolean(confirmation), () => { if (!saving) setConfirmation(null); }, 241, true);
    const busy = useRef(false);
    useEffect(() => {
        const controller = new AbortController();
        const token = getToken();
        setLoading(true); setError(""); setSessions([]);
        (async () => {
            try {
                if (!token) throw new Error("Please sign in.");
                const response = await fetch(API_URL + "/auth/sessions", {headers:{Authorization:"Bearer " + token}, cache:"no-store", signal:controller.signal});
                if (!response.ok) throw new Error("Could not load sessions (HTTP " + response.status + ").");
                const result = await response.json();
                if (!controller.signal.aborted && token === getToken()) setSessions(Array.isArray(result.sessions) ? result.sessions : []);
            } catch (err) {
                if (!controller.signal.aborted) setError(err.message);
            } finally { if (!controller.signal.aborted) setLoading(false); }
        })();
        return () => controller.abort();
    }, [refresh]);

    useEffect(() => {
        const key = event => { if (event.key === "Escape") { event.stopPropagation(); onClose(); } };
        window.addEventListener("keydown",key,true);
        return () => window.removeEventListener("keydown",key,true);
    }, [onClose]);

    async function revoke() {
        if (!confirmation || busy.current) return;
        busy.current = true; setSaving(true); setError("");
        try {
            const token = getToken();
            if (!token) throw new Error("Please sign in.");
            const target = confirmation === "others" ? "others" : encodeURIComponent(confirmation);
            const response = await fetch(API_URL + "/auth/sessions/" + target, {method:"DELETE", headers:{Authorization:"Bearer " + token}});
            if (!response.ok) throw new Error("Could not sign out session (HTTP " + response.status + ").");
            setConfirmation(null); setRefresh(v=>v+1);
        } catch (err) { setError(err.message); }
        finally { busy.current = false; setSaving(false); }
    }
    return <div className="fixed inset-0 z-[240] flex items-center justify-center bg-black/70 p-3">
        <section role="dialog" aria-modal="true" aria-label="Signed-in devices" className="flex max-h-[90dvh] w-full max-w-xl flex-col overflow-hidden rounded-xl border border-[#343434] bg-[#171717] text-[#fafafa] shadow-xl">
            <header className="flex items-center justify-between border-b border-[#343434] p-4"><h2 className="font-semibold">Signed-in devices</h2><button type="button" aria-label="Close" onClick={onClose} className="rounded p-1 hover:bg-white/10"><span className="material-symbols-outlined">close</span></button></header>
            <p className="p-4 text-xs text-[#aaa]">Each row is a separate login session. Device names are estimated from browser information, not verified hardware identities. Signing out another session does not delete files.</p>
            {error && <div role="alert" className="px-4 text-sm text-[#ff7278]">{error} <button type="button" className="underline" onClick={()=>setRefresh(v=>v+1)}>Refresh</button></div>}
            <div className="min-h-0 flex-1 overflow-y-auto px-4">
                {loading ? <p className="py-6 text-center text-sm text-[#aaa]">Loading sessions…</p> : !sessions.length ? <p className="py-6 text-center text-sm text-[#aaa]">No sessions available.</p> : sessions.map(item=><div key={item.id} className="flex items-center gap-2 border-b border-[#303030] py-3">
                    <span className="material-symbols-outlined text-[#aaa]">devices</span>
                    <div className="min-w-0 flex-1"><div className="truncate text-sm">{deviceLabel(item.user_agent)} {item.current && <span className="text-xs text-[#3ecf8e]">· Current session</span>}</div><div className="text-xs text-[#898989]">Signed in {new Date(item.created_at).toLocaleString()}</div></div>
                    {!item.current && <button type="button" disabled={saving} onClick={()=>setConfirmation(item.id)} className="rounded border border-[#633] px-3 py-2 text-xs text-[#ff7278] hover:bg-red-500/10">Sign out</button>}
                </div>)}
            </div>
            {confirmation && <div className="border-t border-[#343434] p-4"><p className="text-sm">Sign out {confirmation === "others" ? "all other sessions" : "this session"}?</p><div className="mt-2 flex gap-2"><button type="button" disabled={saving} onClick={()=>void revoke()} className="rounded bg-[#8d3030] px-3 py-2 text-xs">{saving ? "Signing out…" : "Confirm sign out"}</button><button type="button" disabled={saving} onClick={()=>setConfirmation(null)} className="rounded bg-white/5 px-3 py-2 text-xs">Cancel</button></div></div>}
            <footer className="flex justify-end gap-2 p-4"><button type="button" disabled={loading || saving} onClick={()=>setRefresh(v=>v+1)} className="rounded bg-white/5 px-3 py-2 text-xs">Refresh</button><button type="button" disabled={loading || saving || !sessions.some(s=>!s.current)} onClick={()=>setConfirmation("others")} className="rounded border border-[#633] px-3 py-2 text-xs text-[#ff7278] disabled:opacity-40">Sign out other devices</button></footer>
        </section>
    </div>;
}
