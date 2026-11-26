import {useCallback, useEffect, useRef, useState} from "react";
import {useLocation, useNavigate, useParams} from "react-router-dom";
import {VideoPlayer} from "./dashboard/components/ViewFile.jsx";
import InviteDialog from "./dashboard/components/InviteDialog.jsx";
import {createPartyPresence, partyId, partyRequest, watchPartiesAvailable, watchStreamUrl} from "./dashboard/watchPartyApi.js";

function EndRoomDialog({busy, error, onCancel, onConfirm}) {
    const dialogRef = useRef(null);
    const cancelRef = useRef(null);
    useEffect(() => {
        const dialog = dialogRef.current;
        dialog.showModal();
        cancelRef.current?.focus();
        return () => dialog.close();
    }, []);
    return <dialog ref={dialogRef} role="alertdialog" aria-labelledby="end-room-title" aria-describedby="end-room-description"
        onCancel={event => { event.preventDefault(); if (!busy) onCancel(); }}
        onKeyDown={event => event.stopPropagation()}
        onClick={event => { if (event.target === event.currentTarget && !busy) onCancel(); }}
        className="fixed inset-0 m-auto w-[calc(100%_-_2rem)] max-w-sm rounded-xl border border-[#344239] bg-[#151d18] p-0 text-[#e7eee9] shadow-2xl backdrop:bg-black/70 backdrop:backdrop-blur-sm">
        <div className="p-5 sm:p-6">
            <div className="flex items-start gap-3">
                <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-[#e5484d]/30 bg-[#e5484d]/10 text-[#ff8185]">
                    <span className="material-symbols-outlined text-[22px]" aria-hidden="true">stop_circle</span>
                </div>
                <div className="min-w-0 flex-1">
                    <h2 id="end-room-title" className="text-base font-semibold">End watch party?</h2>
                    <p id="end-room-description" className="mt-2 text-sm leading-6 text-[#a0b3a7]">This will end the room for everyone. All participants will lose access to the shared video and chat.</p>
                    {error && <p role="alert" className="mt-3 text-sm text-[#ff8185]">{error}</p>}
                </div>
            </div>
            <div className="mt-6 flex justify-end gap-2">
                <button ref={cancelRef} type="button" disabled={busy} onClick={onCancel}
                    className="rounded-md border border-[#435248] px-4 py-2 text-sm hover:bg-white/5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#3ecf8e] disabled:opacity-50">Cancel</button>
                <button type="button" disabled={busy} onClick={onConfirm}
                    className="flex items-center gap-2 rounded-md border border-[#e5484d]/40 bg-[#e5484d]/10 px-4 py-2 text-sm font-medium text-[#ff9a9e] hover:bg-[#e5484d]/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#e5484d] disabled:opacity-50">
                    {busy && <span className="material-symbols-outlined animate-spin text-[16px]" aria-hidden="true">progress_activity</span>}
                    {busy ? "Ending…" : "End room"}
                </button>
            </div>
        </div>
    </dialog>;
}

export default function WatchPartyPage() {
    const {roomId} = useParams();
    const navigate = useNavigate();
    const location = useLocation();
    const returnKey = "storelimitless:watch-party-return:" + roomId;
    const isFolderRoute = path => typeof path === "string" && (path === "/home" || path.startsWith("/home/"));
    let returnPath = "/home";
    try {
        const candidate = location.state?.returnPath;
        const saved = sessionStorage.getItem(returnKey);
        if (isFolderRoute(candidate)) {
            returnPath = candidate;
        } else if (isFolderRoute(saved)) returnPath = saved;
    } catch { /* storage may be unavailable */ }
    useEffect(() => {
        try { sessionStorage.setItem(returnKey, returnPath); } catch { /* optional persistence */ }
    }, [returnKey, returnPath]);
    const returnToFolder = () => navigate(returnPath, {replace: true});
    const enabled = watchPartiesAvailable();
    const base = "/" + encodeURIComponent(roomId || "");
    const [room, setRoom] = useState(null);
    const [messages, setMessages] = useState([]);
    const [connectionError, setConnectionError] = useState("");
    const [terminal, setTerminal] = useState("");
    const [actionError, setActionError] = useState("");
    const [receivedAt, setReceivedAt] = useState(0);
    const [chat, setChat] = useState("");
    const [sending, setSending] = useState(false);
    const [inviteOpen, setInviteOpen] = useState(false);
    const [decisionBusy, setDecisionBusy] = useState("");
    const [ending, setEnding] = useState(false);
    const [endOpen, setEndOpen] = useState(false);
    const [endError, setEndError] = useState("");
    const cursor = useRef(0);
    const chatList = useRef(null);
    const pinned = useRef(true);
    const pollRef = useRef(null);
    const playbackQueue = useRef({latest: null, running: false, controller: null});
    const chatRetry = useRef(null);

    useEffect(() => {
        if (!enabled) return;
        const controller = new AbortController();
        const presence = createPartyPresence(base);
        let timer, joined = false, running = false, requestedPresence = false;
        const leave = () => {
            controller.abort();
            window.clearTimeout(timer);
            if (requestedPresence) presence.leave();
        };
        // A bfcache page can resume the same polling effect. Let the server
        // expire it naturally instead of permanently closing its presence ID.
        const pageHide = event => { if (!event.persisted) leave(); };
        const poll = async () => {
            if (controller.signal.aborted || running) return;
            window.clearTimeout(timer);
            running = true;
            let more = false;
            try {
                if (!joined) {
                    await partyRequest(base + "/join", {method:"POST", signal:controller.signal});
                    joined = true;
                }
                const sentAt = performance.now();
                requestedPresence = true;
                const data = await partyRequest(base + "?after=" + cursor.current + "&presence_id=" + presence.id, {signal:controller.signal});
                if (controller.signal.aborted) return;
                setReceivedAt(performance.now() - Math.min(1000, (performance.now() - sentAt) / 2));
                setRoom(data);
                setConnectionError("");
                if (data.status === "declined") { controller.abort(); return; }
                if (data.messages?.length) {
                    const incoming = data.messages;
                    cursor.current = incoming.at(-1).id;
                    more = incoming.length === 200;
                    setMessages(previous => [...previous, ...incoming]);
                }
            } catch (err) {
                if (controller.signal.aborted) return;
                if ([401,403,404,410,422].includes(err.status)) {
                    setTerminal(err.message);
                    controller.abort();
                } else setConnectionError("Connection interrupted. Reconnecting to the watch party…");
            } finally {
                running = false;
                if (!controller.signal.aborted) timer = window.setTimeout(poll, more ? 0 : 1000);
            }
        };
        pollRef.current = poll;
        window.addEventListener("pagehide", pageHide);
        void poll();
        return () => {
            window.removeEventListener("pagehide", pageHide);
            leave();
            pollRef.current = null;
        };
    }, [base, enabled]);

    const publish = useCallback((state) => {
        // Keep at most one in-flight host update; superseded samples are
        // replaced by the newest state so a slow tunnel cannot reorder seeks.
        const queue = playbackQueue.current;
        if (!queue.controller || queue.controller.signal.aborted) return;
        queue.latest = state;
        if (queue.running) return;
        queue.running = true;
        const drain = async () => {
            while (queue.latest && !queue.controller.signal.aborted) {
                const next = queue.latest;
                queue.latest = null;
                try {
                    await partyRequest(base + "/playback", {method:"PUT", body:next, signal:queue.controller.signal});
                } catch (err) {
                    if (!queue.controller.signal.aborted) setActionError(err.message || "Playback synchronization interrupted.");
                    break;
                }
            }
            queue.running = false;
        };
        void drain();
    }, [base]);

    useEffect(() => {
        const queue = {latest: null, running: false, controller: new AbortController()};
        playbackQueue.current = queue;
        return () => queue.controller.abort();
    }, [base]);

    useEffect(() => {
        if (pinned.current && chatList.current) chatList.current.scrollTop = chatList.current.scrollHeight;
    }, [messages.length, room?.members]);

    const act = async (path, body) => {
        setActionError("");
        await partyRequest(base + path, {method:"POST", body});
        void pollRef.current?.();
    };
    const decide = async (username, approve) => {
        if (decisionBusy) return;
        setDecisionBusy(username);
        try {
            await act("/members/" + encodeURIComponent(username), {approve});
        } catch (err) { setActionError(err.message); }
        finally { setDecisionBusy(""); }
    };
    const send = async event => {
        event.preventDefault();
        const value = chat.trim();
        if (!value || sending) return;
        setSending(true);
        const message = chatRetry.current?.text === value ? chatRetry.current : {message_id:partyId(),text:value};
        chatRetry.current = message;
        try {
            await act("/chat", message);
            chatRetry.current = null;
            setChat(current => current.trim() === value ? "" : current);
            pinned.current = true;
        } catch (err) { setActionError(err.message); }
        finally { setSending(false); }
    };
    const end = async () => {
        if (ending) return;
        setEnding(true);
        setEndError("");
        try {
            await partyRequest(base + "/end", {method:"POST"});
            returnToFolder();
        } catch (err) { setEndError(err.message || "Unable to end the watch party."); setEnding(false); }
    };

    const owner = room?.status === "owner";
    const approved = owner || room?.status === "approved";
    const pending = owner ? (room.members || []).filter(member => member.status === "pending") : [];
    const count = Number(owner || Boolean(room?.state?.host_online)) + (room?.members || []).filter(member => member.status === "approved" && member.online).length;
    const playerParty = approved ? {roomId, owner, state:room.state, receivedAt, connected:!connectionError, publish} : null;
    const nativeRoom = Boolean(enabled && approved && room?.stream_token && !terminal && typeof window.AndroidTransfers?.openWatchPartyVideo === "function");
    useEffect(() => {
        if (!nativeRoom) return;
        const nodes = [document.body, document.documentElement];
        const previous = nodes.map(node => [node.style.getPropertyValue("background-color"), node.style.getPropertyPriority("background-color")]);
        nodes.forEach(node => node.style.setProperty("background-color", "transparent", "important"));
        return () => nodes.forEach((node, index) => {
            const [value, priority] = previous[index];
            if (value) node.style.setProperty("background-color", value, priority);
            else node.style.removeProperty("background-color");
        });
    }, [nativeRoom]);
    return <main className={"absolute inset-0 z-30 flex h-[100dvh] min-h-0 flex-col text-[#e7eee9] " + (nativeRoom ? "bg-transparent" : "bg-[#0b0f0c]")}>
        <header className="flex shrink-0 items-center gap-2 border-b border-[#344239] bg-[#151d18] px-3 py-2 sm:px-5">
            <button type="button" onClick={() => returnToFolder()} className="rounded-md border border-[#344239] p-2 text-[#c6d2ca]" aria-label="Back to files">
                <span className="material-symbols-outlined text-[19px]" aria-hidden="true">arrow_back</span>
            </button>
            <div className="min-w-0 flex-1">
                <div className="text-xs font-semibold text-[#3ecf8e]">Watch party{owner ? " · Host" : approved ? " · Viewer" : ""}</div>
                <h1 className="truncate text-sm font-semibold" title={room?.filename}>{room?.filename || "Connecting…"}</h1>
                {room && <p className="truncate text-xs text-[#a0b3a7]">Hosted by {room.owner}{approved ? " · " + count + " participants online" : ""}</p>}
            </div>
            {owner && !terminal && <><button type="button" onClick={() => setInviteOpen(true)} className="rounded-md border border-[#2e8058] px-3 py-2 text-xs font-medium">Invite</button>
                <button type="button" disabled={ending} onClick={() => { setEndError(""); setEndOpen(true); }} className="rounded-md border border-[#7a3d40] px-3 py-2 text-xs text-[#ff9a9e] disabled:opacity-50">End room</button></>}
        </header>
        {!enabled || terminal || room?.status === "declined" ? <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center">
            <span className="material-symbols-outlined text-4xl text-[#ff8185]" aria-hidden="true">lock</span>
            <h2 className="font-semibold">{!enabled ? "Watch parties require a connection to the hosted StoreLimitless backend." : room?.status === "declined" ? "You are not allowed to join this watch party." : terminal}</h2>
            <button type="button" className="rounded-md bg-[#17643d] px-4 py-2 text-sm text-white" onClick={() => returnToFolder()}>Back to files</button>
        </div> : !approved ? <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center">
            <span className="material-symbols-outlined animate-spin text-4xl text-[#3ecf8e]" aria-hidden="true">progress_activity</span>
            <h2 className="text-lg font-semibold">{room ? "Waiting for host approval" : "Opening watch party…"}</h2>
            <p className="max-w-sm text-sm text-[#a0b3a7]">{connectionError || (room ? room.owner + " must approve your request before you can watch." : "Checking your invitation.")}</p>
        </div> : <>
            <div className={"flex min-h-0 shrink-0 flex-col items-center border-b border-[#344239] px-1 py-1 sm:px-4 " + (nativeRoom ? "bg-transparent" : "bg-black")}
                 style={{height:"min(52dvh, 56.25vw, 660px)"}}>
                <div className="flex h-full min-h-0 w-full max-w-[1200px] items-center justify-center">
                    {room.stream_token && <VideoPlayer file={{name:room.filename}} streamUrl={watchStreamUrl(room.stream_token)} party={playerParty}/>}
                </div>
            </div>
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[#344239] bg-[#151d18] px-4 py-2 text-xs text-[#a0b3a7]">
                <span>{connectionError || (!owner && !room.state?.host_online ? "Host disconnected · waiting" : owner ? "You control playback for everyone" : "Following the host's playback")}</span>
                <span className="text-[#3ecf8e]">Group chat</span>
            </div>
            <section className="mx-auto flex w-full max-w-5xl min-h-0 flex-1 flex-col bg-[#0b0f0c]">
                <div ref={chatList} onScroll={event => {
                    const node = event.currentTarget;
                    pinned.current = node.scrollHeight - node.scrollTop - node.clientHeight < 80;
                }} className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3" role="log" aria-label="Watch party chat" aria-live="polite">
                    {messages.map(message => message.kind === "system"
                        ? <p key={message.id} className="text-center text-xs text-[#a0b3a7]">{message.body}</p>
                        : <div key={message.id} className={"flex " + (message.sender === room.username ? "justify-end" : "justify-start")}>
                            <div className={"max-w-[85%] rounded-xl px-3 py-2 text-sm " + (message.sender === room.username ? "bg-[#1d5338]" : "bg-[#1d2a22]")}>
                                <p className="mb-1 text-xs font-semibold text-[#a4e5bd]">{message.sender}{message.sender === room.owner ? " · Host" : ""}</p>
                                <p className="whitespace-pre-wrap break-words">{message.body}</p>
                            </div>
                        </div>)}
                    {pending.map(member => <div key={member.username} className="mx-auto max-w-md rounded-lg border border-[#3a7655] bg-[#18291e] p-3 text-sm">
                        <p><strong>{member.username}</strong> wants to join. Approve this user?</p>
                        <div className="mt-3 flex gap-2">
                            <button type="button" disabled={Boolean(decisionBusy)} onClick={() => void decide(member.username,true)} className="rounded-md bg-[#17643d] px-4 py-2 text-xs font-medium text-white disabled:opacity-50">Approve</button>
                            <button type="button" disabled={Boolean(decisionBusy)} onClick={() => void decide(member.username,false)} className="rounded-md border border-[#7a3d40] px-4 py-2 text-xs text-[#ff9a9e] disabled:opacity-50">Decline</button>
                        </div>
                    </div>)}
                </div>
                {actionError && <p role="alert" className="px-4 py-1 text-xs text-[#ff8185]">{actionError}</p>}
                <form onSubmit={send} className="flex shrink-0 gap-2 border-t border-[#344239] p-3 pb-[max(12px,env(safe-area-inset-bottom))]">
                    <input value={chat} onChange={event => setChat(event.target.value)} maxLength={2000} aria-label="Chat message" placeholder="Type a message…"
                        className="min-w-0 flex-1 rounded-lg border border-[#344239] bg-[#151d18] px-3 py-3 text-sm text-white outline-none focus:border-[#3ecf8e]"/>
                    <button type="submit" disabled={!chat.trim() || sending} className="rounded-lg bg-[#17643d] px-4 text-sm font-semibold text-white disabled:opacity-50">Send</button>
                </form>
            </section>
        </>}
        {endOpen && owner && !terminal && <EndRoomDialog busy={ending} error={endError} onCancel={() => setEndOpen(false)} onConfirm={() => void end()}/>}
        {inviteOpen && owner && !terminal && <InviteDialog onClose={() => setInviteOpen(false)} onInvite={username => act("/invite",{username})}/>}
    </main>;
}
