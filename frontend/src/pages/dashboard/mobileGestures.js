/** Pure gesture decisions shared by mobile web and the Android WebView. */
export function fullscreenSwipe(dx, dy, elapsed, fullscreen) {
    if (elapsed < 0 || elapsed > 1000 || Math.abs(dy) < 52 || Math.abs(dy) < Math.abs(dx) * 1.5) return null;
    if (!fullscreen && dy < 0) return true;
    if (fullscreen && dy > 0) return false;
    return null;
}

export function sidebarSwipe(dx, dy, elapsed, open, allowLeft = true, allowRight = true) {
    if (elapsed < 0 || elapsed > 850 || Math.abs(dx) < 72 || Math.abs(dx) < Math.abs(dy) * 1.6) return null;
    if (dx < 0 && !allowLeft || dx > 0 && !allowRight) return null;
    if (!open) return true;
    return dx < 0 ? false : null;
}
