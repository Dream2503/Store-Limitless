// One temporary same-document history entry protects the directory under
// all open overlays. Keep React Router's key, usr and idx unchanged: the
// guard is not a new route, and a same-entry pop must not restore selection.
const MARKER = "__storelimitlessModalBack";
const routeOf = location => location.pathname + location.search + location.hash;

export function createModalBackController(win, flush, defer = queueMicrotask) {
    const entries = new Map();
    let sequence = 0;
    let armed = null;
    let removing = null;
    let scheduled = false;
    let installed = false;
    const currentRoute = () => routeOf(win.location);
    const marker = () => win.history.state?.[MARKER] || null;
    const top = () => [...entries.values()].filter(entry => entry.route === currentRoute())
        .sort((a, b) => b.priority - a.priority || b.order - a.order)[0];

    function schedule() {
        if (scheduled) return;
        scheduled = true;
        defer(() => {
            scheduled = false;
            if (installed) reconcile();
        });
    }

    function dismiss() {
        const entry = top();
        if (!entry) return false;
        // Commit the close before re-arming the guard. A busy dialog may
        // intentionally consume Back without closing, just like its Cancel.
        flush(() => entry.close());
        schedule();
        return true;
    }

    function reconcile() {
        if (win.AndroidTransfers) return; // Native Back delegates directly.
        const current = marker();
        armed = current;
        if (removing && current?.id === removing) return;
        removing = null;
        if (!top()) {
            if (current) {
                removing = current.id;
                win.history.back();
            }
            return;
        }
        if (current) return;
        const state = win.history.state || {};
        const next = {id: String(Date.now()) + ":" + (++sequence), route: currentRoute(),
            key: state.key ?? null, idx: state.idx ?? null};
        try {
            win.history.pushState({...state, [MARKER]: next}, "", win.location.href);
            armed = next;
        } catch {
            // Browser history can be rate-limited; keyboard/native dismissal
            // remains usable. Do not replace or navigate a real folder entry.
        }
    }

    function onPop(event) {
        const previous = armed;
        const next = event.state?.[MARKER] || null;
        armed = next;
        const wasRemoval = Boolean(previous && removing === previous.id);
        removing = null;
        if (previous && !next && previous.route === currentRoute() &&
            previous.key === (event.state?.key ?? null) &&
            previous.idx === (event.state?.idx ?? null)) {
            // The browser has landed on the original, identical router entry.
            // Do not dispatch this synthetic POP to React Router or other
            // directory-history listeners. A manual close never closes a
            // second overlay. Real route changes are always allowed through.
            event.stopImmediatePropagation();
            if (!wasRemoval) dismiss();
            schedule();
        }
        // Forward can revisit a closed guard with exactly the same router key,
        // so React Router might not commit a new location. Reconcile it here
        // as well. For real route changes App also reconciles after commit.
        if (next) schedule();
    }

    function onKey(event) {
        if (event.defaultPrevented || event.isComposing || event.repeat ||
            event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        if (event.key !== "Escape" && event.key !== "Backspace") return;
        if (event.key === "Backspace" && (event.target?.isContentEditable ||
            event.target?.closest?.("input, textarea, select, [contenteditable=true]"))) return;
        if (!top()) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        dismiss();
    }

    return {
        register(route, priority, close) {
            const id = ++sequence;
            entries.set(id, {route, priority, close, order: id});
            schedule();
            return () => { entries.delete(id); schedule(); };
        },
        dismiss,
        sync: schedule,
        install() {
            installed = true;
            win.addEventListener("popstate", onPop, true);
            win.addEventListener("keydown", onKey, true);
            schedule();
            return () => {
                installed = false;
                win.removeEventListener("popstate", onPop, true);
                win.removeEventListener("keydown", onKey, true);
            };
        },
    };
}
