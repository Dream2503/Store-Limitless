/** Uniform slide geometry keeps navigation independent of asynchronous rendering. */
export const SLIDE_GAP = 16;
export function slideViewport(count, height, scrollTop, viewportHeight, maxScroll, requested = null) {
    if (!count || height <= 0) return {index:0, first:0, last:-1};
    const stride = height + SLIDE_GAP;
    const top = Math.max(0, scrollTop);
    const visibleHeight = Math.max(1, viewportHeight);
    const limit = value => Math.max(0, Math.min(count - 1, value));
    // Select the slide at the top of the viewport, with a small tolerance
    // for the gap. At the bottom, select the last slide even if it is short.
    const atBottom = maxScroll > 1 && top >= maxScroll - 1;
    const index = requested != null ? limit(requested) :
        atBottom ? count - 1 : limit(Math.floor((top + Math.min(24, stride / 2)) / stride));
    const first = limit(Math.floor((top - visibleHeight) / stride));
    const last = limit(Math.floor((top + 2 * visibleHeight) / stride));
    return {index, first:Math.min(first,index), last:Math.max(last,index)};
}
export function slideScrollTarget(index, count, height, maxScroll) {
    if (!count || height <= 0) return 0;
    const bounded = Math.max(0, Math.min(count - 1, index));
    return Math.max(0, Math.min(maxScroll, bounded * (height + SLIDE_GAP)));
}
