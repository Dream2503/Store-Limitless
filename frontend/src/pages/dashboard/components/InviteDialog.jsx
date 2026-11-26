import {useEffect, useRef, useState} from "react";

export default function InviteDialog({onInvite, onClose}) {
    const [username, setUsername] = useState("");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const input = useRef(null);
    useEffect(() => { input.current?.focus(); }, []);
    const submit = async event => {
        event.preventDefault();
        const value = username.trim();
        if (!value || busy) return;
        setBusy(true);
        setError("");
        try {
            await onInvite(value);
            onClose();
        } catch (err) {
            setError(err.message || "Invitation could not be sent.");
        } finally {
            setBusy(false);
        }
    };
    return <div className="fixed inset-0 z-[500] flex items-center justify-center bg-black/70 p-4"
                onClick={event => { if (event.target === event.currentTarget && !busy) onClose(); }}>
        <form role="dialog" aria-modal="true" aria-labelledby="invite-title" onSubmit={submit}
              onKeyDown={event => { event.stopPropagation(); if (event.key === "Escape" && !busy) onClose(); }}
              className="w-full max-w-sm space-y-4 rounded-xl border border-[#344239] bg-[#151d18] p-5 text-[#e7eee9] shadow-xl">
            <div><h2 id="invite-title" className="text-lg font-semibold">Invite to watch together</h2>
                <p className="mt-1 text-xs text-[#a0b3a7]">Your friend receives a notification. You decide whether to approve their join request.</p></div>
            <label className="block text-sm">Username
                <input ref={input} value={username} onChange={event => setUsername(event.target.value)} required maxLength={32}
                       autoComplete="off" placeholder="Enter their exact username"
                       className="mt-2 w-full rounded-md border border-[#435248] bg-[#0b120e] p-3 text-white outline-none focus:border-[#3ecf8e]"/>
            </label>
            {error && <p role="alert" className="text-sm text-[#ff8185]">{error}</p>}
            <div className="flex justify-end gap-2">
                <button type="button" disabled={busy} onClick={onClose} className="rounded-md border border-[#435248] px-4 py-2 text-sm disabled:opacity-50">Cancel</button>
                <button disabled={!username.trim() || busy} className="rounded-md bg-[#17643d] px-4 py-2 text-sm font-medium text-white disabled:opacity-50">{busy ? "Inviting…" : "Invite"}</button>
            </div>
        </form>
    </div>;
}
