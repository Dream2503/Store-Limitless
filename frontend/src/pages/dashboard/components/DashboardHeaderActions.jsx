import {useEffect, useRef, useState} from "react";
import {useNavigate} from "react-router-dom";
import {useTheme} from "../../../theme-context.js";
import {ThemeToggle} from "../../../ThemeContext.jsx";

export default function DashboardHeaderActions({active, loadingFiles, onForceRefresh}) {
    const navigate = useNavigate();
    const {theme, toggleTheme} = useTheme();
    const [menu, setMenu] = useState("");
    const ref = useRef(null);
    useEffect(() => {
        if (!active || !menu) return;
        const close = event => { if (!ref.current?.contains(event.target)) setMenu(""); };
        const escape = event => { if (event.key === "Escape") setMenu(""); };
        document.addEventListener("pointerdown", close);
        document.addEventListener("keydown", escape);
        return () => { document.removeEventListener("pointerdown", close); document.removeEventListener("keydown", escape); };
    }, [active, menu]);
    const toggle = value => setMenu(current => current === value ? "" : value);
    const compactHeader = Boolean(window.AndroidTransfers && !window.AndroidTransfers.isHostedBackend?.());
    if (compactHeader) return <div className="ml-4 flex shrink-0 items-center gap-2">
        <button type="button" className="clipboard-nav-button" aria-label="Open cross-device clipboard" title="Cross-device clipboard" onClick={() => navigate("/clipboard")}>
            <span className="material-symbols-outlined text-[19px]" aria-hidden="true">content_paste</span>
        </button>
        <button type="button" disabled={loadingFiles} className="clipboard-nav-button disabled:opacity-50" aria-label="Refresh from PostgreSQL and sync clipboard" onClick={() => void onForceRefresh()}>
            <span className="material-symbols-outlined text-[19px]" aria-hidden="true">refresh</span>
        </button>
        <ThemeToggle/>
    </div>;
    return <div ref={ref} className="relative ml-4 flex shrink-0 items-center gap-2">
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
    </div>;
}
