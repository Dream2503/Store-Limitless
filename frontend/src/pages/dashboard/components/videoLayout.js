/** Contain the real video image, with a separate accessible control strip. */
export const DEFAULT_VIDEO_ASPECT = 16 / 9;
export function validVideoAspect(value) {
    return Number.isFinite(value) && value > 0 ? value : DEFAULT_VIDEO_ASPECT;
}

export function videoLayout(width, height, aspect, controlHeight = 64) {
    const w = Math.max(1, Number.isFinite(width) ? width : 1);
    const h = Math.max(1, Number.isFinite(height) ? height : 1);
    const ratio = validVideoAspect(aspect);
    const reserve = Math.min(Math.max(0, h - 1), Math.max(0, Number.isFinite(controlHeight) ? controlHeight : 64));
    const pictureWidth = Math.min(w, (h - reserve) * ratio);
    const pictureHeight = pictureWidth / ratio;
    const top = Math.max(0, (h - pictureHeight - reserve) / 2);
    const controlsWidth = Math.min(w, Math.max(pictureWidth, 320));
    return {
        picture: {left: (w-pictureWidth)/2, top, width: pictureWidth, height: pictureHeight},
        controls: {left: (w-controlsWidth)/2, top: top+pictureHeight, width: controlsWidth, height: reserve},
    };
}

export function inlinePlayerHeight(width, availableHeight, aspect, controlHeight = 64) {
    return Math.max(1, Math.min(availableHeight, width / validVideoAspect(aspect) + controlHeight));
}
