/**
 * Phone-only top-edge reload. Gesture ownership is fixed at touch start;
 * the floating tray, player, controls and modal surfaces never own refresh.
 * This is a normal reload, not the explicit PostgreSQL metadata rebuild.
 */
export const REFRESH_THRESHOLD = 110;
const DIRECTION_THRESHOLD = 12;
const MARKER_KEY = "storelimitless:pull-refresh";
const MARKER_TTL = 60_000;
const BLOCKED = ".ytp-player, [data-no-pull-refresh], [role='dialog'], input, textarea, select, [contenteditable], [role='slider']";
const PHONE_QUERY = "(max-width: 767px) and (any-pointer: coarse)";

// Pure gesture decision; a pull can be disarmed by moving back up.
export function pullDecision(dx, dy) {
    if (!Number.isFinite(dx) || !Number.isFinite(dy)) return {state: "cancel", progress: 0};
    const x = Math.abs(dx);
    if (dy < -DIRECTION_THRESHOLD || (x > DIRECTION_THRESHOLD && x > Math.max(0, dy))) {
        return {state: "cancel", progress: 0};
    }
    if (dy < DIRECTION_THRESHOLD || dy < x * 1.6) return {state: "waiting", progress: 0};
    const progress = Math.min(1, dy / REFRESH_THRESHOLD);
    return {state: progress >= 1 ? "armed" : "pulling", progress};
}

export function isAtTopOfScrollChain(target) {
    let element = target instanceof Element ? target : null;
    while (element) {
        const style = window.getComputedStyle(element);
        const canScrollY = /(auto|scroll|overlay)/.test(style.overflowY)
            && element.scrollHeight > element.clientHeight + 1;
        if (canScrollY && element.scrollTop > 1) return false;
        element = element.parentElement;
    }
    return window.scrollY <= 1 && document.documentElement.scrollTop <= 1 && document.body.scrollTop <= 1;
}

let indicator = null;
let bootIndicator = false;
let bootTimeout = null;

function getIndicator() {
    if (indicator?.isConnected) return indicator;
    const element = document.createElement("div");
    element.className = "sl-pull-refresh";
    element.dataset.state = "hidden";
    element.setAttribute("role", "status");
    element.setAttribute("aria-live", "polite");
    element.setAttribute("aria-hidden", "true");
    const track = document.createElement("span");
    track.className = "sl-pull-refresh-track";
    track.setAttribute("aria-hidden", "true");
    const fill = document.createElement("span");
    fill.className = "sl-pull-refresh-fill";
    track.append(fill);
    const label = document.createElement("span");
    label.className = "sl-pull-refresh-label";
    element.append(track, label);
    document.body.append(element);
    indicator = element;
    return element;
}

function showIndicator(state, progress = 0) {
    const element = getIndicator();
    element.dataset.state = state;
    element.setAttribute("aria-hidden", state === "hidden" ? "true" : "false");
    element.style.setProperty("--sl-pull-progress", String(progress));
    element.style.setProperty("--sl-pull-offset", state === "loading" ? "0px" : `${Math.round(-18 + progress * 24)}px`);
    const label = element.querySelector(".sl-pull-refresh-label");
    const message = {pulling: "Pull to refresh", armed: "Release to refresh", loading: "Refreshing…", hidden: ""}[state];
    if (label.textContent !== message) label.textContent = message;
}

function hideIndicator() {
    if (indicator?.isConnected) showIndicator("hidden");
}

// sessionStorage is tab-scoped; do not revive an unrelated or stale reload.
export function restoreReloadIndicator() {
    try {
        const marker = JSON.parse(sessionStorage.getItem(MARKER_KEY) || "null");
        sessionStorage.removeItem(MARKER_KEY);
        const age = Date.now() - (marker?.at ?? 0);
        if (!marker || marker.url !== location.href || age < 0 || age > MARKER_TTL) return;
        bootIndicator = true;
        // Apply the stored theme before React mounts, avoiding a dark flash.
        try { if (localStorage.getItem("storelimitless-theme") === "light") document.documentElement.dataset.theme = "light"; } catch { /* theme storage optional */ }
        showIndicator("loading", 1);
        bootTimeout = window.setTimeout(finishReloadIndicator, MARKER_TTL);
    } catch { /* Storage may be restricted. The pre-reload indicator still works. */ }
}

export function finishReloadIndicator() {
    if (!bootIndicator) return;
    window.clearTimeout(bootTimeout);
    // Keep the boot flag through StrictMode effect cleanup and the first
    // committed paint. A newly started pull is not hidden by this callback.
    window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
        if (!bootIndicator) return;
        bootIndicator = false;
        if (indicator?.dataset.state === "loading") hideIndicator();
    }));
}

export function installTopEdgeRefresh() {
    const phone = window.matchMedia(PHONE_QUERY);
    let installed = false;
    let gesture = null;
    let reloading = false;
    let reloadTimer = null;
    let recoveryTimer = null;
    let suppressClickUntil = 0;
    const reset = () => {
        gesture = null;
        if (!reloading && !bootIndicator) hideIndicator();
    };
    const blocked = target => target instanceof Element && Boolean(target.closest(BLOCKED));

    const start = event => {
        if (reloading || bootIndicator) return;
        reset();
        if (event.touches.length !== 1 || event.defaultPrevented || blocked(event.target)
            || !isAtTopOfScrollChain(event.target)) return;
        const touch = event.touches[0];
        gesture = {id: touch.identifier, x: touch.clientX, y: touch.clientY, target: event.target,
            startedAt: event.timeStamp, claimed: false, state: "waiting"};
    };
    const move = event => {
        const current = gesture;
        if (!current || reloading) return;
        const touch = event.touches[0];
        // Document-level drag/selection handlers run before this window
        // listener; respect their preventDefault instead of stealing the touch.
        if (event.defaultPrevented || event.touches.length !== 1 || touch?.identifier !== current.id
            || blocked(current.target) || !isAtTopOfScrollChain(current.target)) {
            reset();
            return;
        }
        const decision = pullDecision(touch.clientX - current.x, touch.clientY - current.y);
        // A stationary hold can start the dashboard's 430ms long-press action.
        if (decision.state === "cancel" || (!current.claimed && event.timeStamp - current.startedAt >= 430)) {
            reset();
            return;
        }
        current.state = decision.state;
        if (decision.state === "waiting") {
            // At scrollTop zero the downward direction cannot scroll content.
            // Reserve that direction on the first small motion, before Chromium
            // makes the rest of the gesture non-cancelable. Upward/horizontal
            // scrolling remains available and a reversed pull never reloads.
            const dx = touch.clientX - current.x;
            const dy = touch.clientY - current.y;
            if (dy > 0 && dy >= Math.abs(dx) * 1.6 && event.cancelable) event.preventDefault();
            if (!bootIndicator) hideIndicator();
            return;
        }
        if (!event.cancelable && !current.claimed) {
            reset(); // The browser already owns native scrolling.
            return;
        }
        current.claimed = true;
        if (event.cancelable) event.preventDefault();
        showIndicator(decision.state, decision.progress);
    };

    const end = event => {
        const current = gesture;
        gesture = null;
        if (!current || reloading) return;
        const touch = Array.from(event.changedTouches).find(item => item.identifier === current.id);
        if (current.claimed) suppressClickUntil = performance.now() + 400;
        if (!touch || event.touches.length || event.defaultPrevented || !current.claimed
            || current.state !== "armed" || blocked(current.target)
            || !isAtTopOfScrollChain(current.target)
            || pullDecision(touch.clientX - current.x, touch.clientY - current.y).state !== "armed") {
            hideIndicator();
            return;
        }
        if (event.cancelable) event.preventDefault();
        reloading = true;
        showIndicator("loading", 1);
        // Give the loading state a visible frame before unloading the page.
        reloadTimer = window.setTimeout(() => {
            try { sessionStorage.setItem(MARKER_KEY, JSON.stringify({url: location.href, at: Date.now()})); } catch { /* optional */ }
            try { window.location.reload(); } catch { /* navigation may be denied */ }
            // A cancelled navigation must not leave the current page frozen.
            recoveryTimer = window.setTimeout(() => {
                reloading = false;
                try { sessionStorage.removeItem(MARKER_KEY); } catch { /* optional */ }
                hideIndicator();
            }, 8000);
        }, 160);
    };
    const click = event => {
        if (event.detail !== 0 && performance.now() < suppressClickUntil) {
            event.preventDefault();
            event.stopPropagation();
        }
    };
    const cancel = () => reset();
    const add = () => {
        if (installed) return;
        installed = true;
        // Capture start even for portal content that stops bubbling. Keep move
        // at window bubble so a document-level drag can claim it first.
        window.addEventListener("touchstart", start, {passive: true, capture: true});
        window.addEventListener("touchmove", move, {passive: false});
        window.addEventListener("touchend", end, {passive: false});
        window.addEventListener("touchcancel", cancel, {passive: true});
        window.addEventListener("click", click, true);
        window.addEventListener("blur", cancel);
    };
    const remove = () => {
        if (!installed) return;
        installed = false;
        window.removeEventListener("touchstart", start, true);
        window.removeEventListener("touchmove", move);
        window.removeEventListener("touchend", end);
        window.removeEventListener("touchcancel", cancel);
        window.removeEventListener("click", click, true);
        window.removeEventListener("blur", cancel);
        window.clearTimeout(reloadTimer);
        window.clearTimeout(recoveryTimer);
        reloading = false;
        suppressClickUntil = 0;
        reset();
    };
    const sync = () => phone.matches ? add() : remove();
    sync();
    phone.addEventListener("change", sync);
    return () => {
        phone.removeEventListener("change", sync);
        remove();
        if (!bootIndicator && indicator?.dataset.state !== "loading") {
            indicator?.remove();
            indicator = null;
        }
    };
}
