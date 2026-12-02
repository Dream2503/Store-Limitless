/** Pure gesture decisions shared by mobile web and the Android WebView. */
export function fullscreenExitDistance(height, topEdge = false) {
    const h = Number.isFinite(height) && height > 0 ? height : 640;
    const normal = Math.max(150, Math.min(300, h * .38));
    // A status-bar reveal begins at the screen edge. Require a longer,
    // deliberate drag there, in either portrait or landscape.
    return topEdge ? Math.max(normal, Math.min(440, h * .65)) : normal;
}

export function fullscreenTopEdge(y, height) {
    return Number.isFinite(y) && y >= 0 && y <= Math.min(64, height * .15);
}

export function fullscreenSwipe(dx, dy, elapsed, fullscreen, height = 640, topEdge = false) {
    if (elapsed < 0 || elapsed > 1000 || Math.abs(dy) < Math.abs(dx) * 1.5) return null;
    if (!fullscreen && dy <= -52) return true;
    if (fullscreen && dy >= fullscreenExitDistance(height, topEdge)) return false;
    return null;
}

/** Do not shrink fullscreen during a short status-bar reveal gesture. */
export function fullscreenPreviewDistance(height, topEdge = false) {
    // Keep the video stationary until the exit threshold is reached.
    return fullscreenExitDistance(height, topEdge);
}

export function sidebarSwipe(dx, dy, elapsed, open, allowLeft = true, allowRight = true) {
    if (elapsed < 0 || elapsed > 850 || Math.abs(dx) < 72 || Math.abs(dx) < Math.abs(dy) * 1.6) return null;
    if (dx < 0 && !allowLeft || dx > 0 && !allowRight) return null;
    if (!open) return true;
    return dx < 0 ? false : null;
}


export function drawerProgress(dx, width, open, direction) {
    if (!Number.isFinite(dx) || !Number.isFinite(width) || width <= 0) return open ? 1 : 0;
    const distance = open ? dx : dx * direction;
    return Math.max(0, Math.min(1, (open ? 1 : 0) + distance / width));
}

export function interpolateVideoRect(from, to, progress) {
    const t = Math.max(0, Math.min(1, progress));
    return Object.fromEntries(["left", "top", "width", "height"].map(key =>
        [key, from[key] + (to[key] - from[key]) * t]));
}

export function videoSwipeProgress(dy, height, fullscreen, topEdge = false) {
    if (!Number.isFinite(dy) || !Number.isFinite(height) || height <= 0) return 0;
    const deadZone = fullscreen ? fullscreenPreviewDistance(height, topEdge) : 0;
    const distance = (fullscreen ? dy : -dy) - deadZone;
    return Math.max(0, Math.min(.92, distance / Math.max(180, height * .45 - deadZone)));
}

/** Reconstruct the inline rectangle after a physical rotation. */
export function inlineVideoRect(saved, viewport, aspect = 16 / 9) {
    if (saved && Math.abs(saved.viewportWidth - viewport.width) < 2 &&
        Math.abs(saved.viewportHeight - viewport.height) < 2) return saved.rect;
    const top = Math.min(56, viewport.height/4);
    const ratio = Number.isFinite(aspect) && aspect > 0 ? aspect : 16 / 9;
    const width = viewport.width;
    const height = Math.min(viewport.height - top, width / ratio);
    return {left:0, top, width, height};
}

/** A backdrop tap is a fresh physical pointer, not the end of an opening swipe. */
export function drawerBackdropTap(start, end) {
    return Boolean(start && end && start.id === end.id &&
        Math.hypot(end.x - start.x, end.y - start.y) <= 12);
}
