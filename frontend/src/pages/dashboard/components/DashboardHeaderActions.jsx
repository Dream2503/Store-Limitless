import {useEffect, useRef, useState} from "react";
import {useNavigate} from "react-router-dom";
import {useTheme} from "../../../theme-context.js";
import {ThemeToggle} from "../../../ThemeContext.jsx";
import {partyRequest, watchPartiesAvailable} from "../watchPartyApi.js";

export default function DashboardHeaderActions({active, loadingFiles, onForceRefresh}) {
    const navigate = useNavigate();
    const {theme, toggleTheme} = useTheme();
    const [menu, setMenu] = useState("");
    const [items, setItems] = useState([]);
    const [error, setError] = useState("");
    const ref = useRef(null);
    const enabled = watchPartiesAvailable();
    useEffect(() => {
        if (!active || !enabled) return;
        const controller = new AbortController();
        let timer;
        const poll = async () => {
            try {
                const data = await partyRequest("/notifications", {signal: controller.signal});
                if (!controller.signal.aborted) {
                    setItems(data.items || []);
                    setError("");
                }
            } catch {
                if (!controller.signal.aborted) setError("Unable to refresh notifications.");
            } finally {
                if (!controller.signal.aborted) timer = window.setTimeout(poll, 4000);
            }
        };
        void poll();
        return () => { controller.abort(); window.clearTimeout(timer); };
    }, [active, enabled]);
    useEffect(() => {
        if (!menu) return;
        const close = event => { if (!ref.current?.contains(event.target)) setMenu(""); };
        const escape = event => { if (event.key === "Escape") setMenu(""); };
        document.addEventListener("pointerdown", close);
        document.addEventListener("keydown", escape);
        return () => { document.removeEventListener("pointerdown", close); document.removeEventListener("keydown", escape); };
    }, [menu]);
    const unread = items.filter(item => item.status === "invited").length;
    const toggle = value => setMenu(current => current === value ? "" : value);
    if (!enabled) return <div className="ml-4 flex shrink-0 items-center gap-2">
        <button type="button" className="clipboard-nav-button" aria-label="Open cross-device clipboard" title="Cross-device clipboard" onClick={() => navigate("/clipboard")}>
            <span className="material-symbols-outlined text-[19px]" aria-hidden="true">content_paste</span>
        </button>
        <button type="button" disabled={loadingFiles} className="clipboard-nav-button disabled:opacity-50" aria-label="Refresh from PostgreSQL and sync clipboard" onClick={() => void onForceRefresh()}>
            <span className="material-symbols-outlined text-[19px]" aria-hidden="true">refresh</span>
        </button>
        <ThemeToggle/>
    </div>;
    return <div ref={ref} className="relative ml-4 flex shrink-0 items-center gap-2">
        <button type="button" className="clipboard-nav-button relative" aria-label={"Notifications" + (unread ? ", " + unread + " new invitations" : "")}
            aria-expanded={menu === "notifications"} onClick={() => toggle("notifications")} title="Watch party notifications">
            <span className="material-symbols-outlined text-[19px]" aria-hidden="true">notifications</span>
            {unread > 0 && <span className="absolute -right-1 -top-1 min-w-[16px] rounded-full bg-[#3ecf8e] px-1 text-center text-[10px] font-bold text-[#08130c]">{unread}</span>}
        </button>
        <button type="button" className="clipboard-nav-button" aria-label="Open cross-device clipboard" title="Cross-device clipboard" onClick={() => navigate("/clipboard")}>
            <span className="material-symbols-outlined text-[19px]" aria-hidden="true">content_paste</span>
        </button>
        <button type="button" className="clipboard-nav-button" aria-label="More options" aria-expanded={menu === "settings"} onClick={() => toggle("settings")}>
            <span className="material-symbols-outlined text-[19px]" aria-hidden="true">more_vert</span>
        </button>
        {menu === "settings" && <div className="absolute right-0 top-full z-[80] mt-2 w-56 rounded-lg border border-[#344239] bg-[#151d18] p-1.5 text-[#e7eee9] shadow-xl">
            <button type="button" onClick={() => { toggleTheme(); setMenu(""); }} className="flex w-full items-center gap-2 rounded p-2 text-left text-sm hover:bg-white/5">
                <span className="material-symbols-outlined text-[18px]" aria-hidden="true">{theme === "dark" ? "light_mode" : "dark_mode"}</span>
                Switch to {theme === "dark" ? "light" : "dark"} mode
            </button>
            <button type="button" disabled={loadingFiles} onClick={() => { setMenu(""); void onForceRefresh(); }} className="flex w-full items-center gap-2 rounded p-2 text-left text-sm hover:bg-white/5 disabled:opacity-50">
                <span className="material-symbols-outlined text-[18px]" aria-hidden="true">refresh</span>Hard refresh
            </button>
        </div>}
        {menu === "notifications" && <section aria-label="Watch party invitations" className="absolute right-0 top-full z-[80] mt-2 max-h-[60vh] w-[min(330px,calc(100vw-32px))] overflow-y-auto rounded-lg border border-[#344239] bg-[#151d18] p-3 text-[#e7eee9] shadow-xl">
            <h2 className="mb-2 text-sm font-semibold">Notifications</h2>
            {error && <p role="alert" className="mb-2 text-xs text-[#ff8185]">{error}</p>}
            {!items.length && <p className="py-4 text-sm text-[#a0b3a7]">No watch party invitations.</p>}
            {items.map(item => <button key={item.room_id} type="button" onClick={() => { setMenu(""); navigate("/watch-party/" + item.room_id, {state: {returnPath: window.location.pathname.startsWith("/home") ? window.location.pathname : "/home"}}); }}
                className="mb-1 block w-full rounded-md border border-[#344239] p-3 text-left text-sm hover:bg-white/5">
                <div className="flex items-center gap-2 font-semibold">{item.status === "owner" ? "Your watch party" : item.owner + " invited you"}{item.status === "invited" && <span className="h-2 w-2 rounded-full bg-[#3ecf8e]"/>}</div>
                <div className="mt-1 break-all text-xs text-[#a0b3a7]">{item.filename}</div>
                <div className="mt-2 text-xs text-[#3ecf8e]">{{invited:"Open invitation",pending:"Waiting for approval",approved:"Join watch party",declined:"Invitation declined",owner:"Return to room"}[item.status]}</div>
            </button>)}
        </section>}
    </div>;
}
