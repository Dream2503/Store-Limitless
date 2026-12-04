import {useLayoutEffect, useRef} from "react";
import {flushSync} from "react-dom";
import {useLocation} from "react-router-dom";
import {createModalBackController} from "./modalBackNavigation.js";

const controller = createModalBackController(window, flushSync);
export const dismissTopModal = controller.dismiss;
export const installModalBack = controller.install;
export const syncModalBackHistory = controller.sync;
export const hasModalHistoryEntry = controller.hasHistoryEntry;

// Priority follows the actual overlay layers; nested pickers beat their
// parent. Re-register only when a layer opens or its visible route changes.
export function useModalBack(open, close, priority = 100, dashboardOnly = false) {
    const location = useLocation();
    const route = location.pathname + location.search + location.hash;
    const latest = useRef(close);
    useLayoutEffect(() => { latest.current = close; }, [close]);
    const enabled = Boolean(open && (!dashboardOnly || /^\/home(?:\/|$)/.test(location.pathname)));
    useLayoutEffect(() => {
        if (!enabled) return undefined;
        return controller.register(route, priority, () => latest.current());
    }, [enabled, route, priority]);
}
