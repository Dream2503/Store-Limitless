/** Contain the video; reserve a control strip only in inline mode. */
export const DEFAULT_VIDEO_ASPECT = 16 / 9;
export function validVideoAspect(value) {
    return Number.isFinite(value) && value > 0 ? value : DEFAULT_VIDEO_ASPECT;
}

export function videoLayout(width, height, aspect, controlHeight = 64, fullscreen = false) {
    const w = Math.max(1, Number.isFinite(width) ? width : 1);
    const h = Math.max(1, Number.isFinite(height) ? height : 1);
    const ratio = validVideoAspect(aspect);
    const reserve = Math.min(Math.max(0, h - 1), Math.max(0, Number.isFinite(controlHeight) ? controlHeight : 64));
    const pictureSpace = fullscreen ? h : h - reserve;
    const pictureWidth = Math.min(w, pictureSpace * ratio);
    const pictureHeight = pictureWidth / ratio;
    const top = Math.max(0, (pictureSpace - pictureHeight) / 2);
    const controlsWidth = fullscreen ? w : Math.min(w, Math.max(pictureWidth, 320));
    return {
        picture: {left: (w-pictureWidth)/2, top, width: pictureWidth, height: pictureHeight},
        controls: {left: (w-controlsWidth)/2, top: fullscreen ? h-reserve : top+pictureHeight, width: controlsWidth, height: reserve},
    };
}

export function inlinePlayerHeight(width, availableHeight, aspect, controlHeight = 64) {
    return Math.max(1, Math.min(availableHeight, width / validVideoAspect(aspect) + controlHeight));
}
