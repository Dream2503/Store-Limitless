/**
 * Android Back uses the SPA history rather than WebView.canGoBack(), which
 * can omit same-document navigations following an automatic auth redirect.
 * This helper is deliberately independent of React and the native bridge.
 */
export function historyIndex(state) {
    return Number.isInteger(state?.idx) && state.idx >= 0 ? state.idx : null;
}

export function androidBackAction({pathname, search = "", state, index, floor, authenticated}) {
    if (index !== null && floor !== null && index > floor) {
        return {type: "history"};
    }

    // A restored document or a cold deep link may have no earlier SPA entry.
    // Walk one folder level rather than closing the activity.
    if (pathname.startsWith("/home/")) {
        const parts = pathname.split("/").filter(Boolean);
        if (parts.length > 1) return {type: "route", to: "/" + parts.slice(0, -1).join("/")};
        return {type: "route", to: "/home"};
    }

    if (/^\/f\/[^/]+\/?$/.test(pathname)) {
        const params = new URLSearchParams(search);
        const parts = (params.get("path") || "").split("/").filter(Boolean);
        if (parts.length) {
            parts.pop();
            if (parts.length) params.set("path", parts.join("/"));
            else params.delete("path");
            const query = params.toString();
            return {type: "route", to: pathname + (query ? "?" + query : "")};
        }
    }

    if (authenticated && /^\/view\/[^/]+\/?$/.test(pathname)) {
        if (typeof state?.returnTo === "string" && /^\/home(?:\/[^?#]*)?$/.test(state.returnTo)) return {type: "route", to: state.returnTo};
        const directory = state?.fileNavigation?.directory;
        if (typeof directory === "string") {
            const parts = directory.split("/").filter(Boolean);
            if (parts[0] === "home" && parts.every(part => part !== "." && part !== "..")) {
                return {type: "route", to: "/" + parts.map(encodeURIComponent).join("/")};
            }
        }
        return {type: "route", to: "/home"};
    }
    if (authenticated && ["/upload", "/upload-tray", "/clipboard", "/dashboard"].includes(pathname)) {
        return {type: "route", to: "/home"};
    }
    if (pathname.startsWith("/guide/")) return {type: "route", to: "/guide"};
    return {type: "exit"};
}

/** A preview opened from a live directory owns exactly one history entry. */
export function previewReturnAction(state, index, fallback = "/home") {
    const candidate = state?.returnTo;
    if (typeof candidate === "string" && /^\/home(?:\/[^?#]*)?$/.test(candidate)) {
        if (Number.isInteger(state.returnIndex) && index === state.returnIndex + 1) {
            return {type: "history"};
        }
        return {type: "route", to: candidate};
    }
    return {type: "route", to: fallback};
}
