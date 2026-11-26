/** Subtitle layout in CSS pixels, relative to the contained video image. */
export function subtitleLayout(width, height, videoWidth, videoHeight, controlsHeight = 0, scale = 1) {
    width = Math.max(1, width);
    height = Math.max(1, height);
    const aspect = videoWidth > 0 && videoHeight > 0 ? videoWidth / videoHeight : 16 / 9;
    const pictureHeight = Math.min(height, width / aspect);
    const letterbox = (height - pictureHeight) / 2;
    const safeBottom = Math.max(pictureHeight * 0.07, controlsHeight ? controlsHeight + 6 - letterbox : 0);
    const bottom = Math.min(pictureHeight * 0.35, safeBottom);
    const fontSize = Math.round(Math.min(36, Math.max(12, Math.min(28, Math.max(14, pictureHeight * 0.028)) * scale)));
    return {fontSize, cueLine: 100 - bottom / pictureHeight * 100, overlayBottom: letterbox + bottom};
}

/** Preserve explicitly authored cue positions; move only default captions. */
export function positionDefaultCues(track, managed, line) {
    for (const cue of Array.from(track?.activeCues || [])) {
        if (!cue || (!managed.has(cue) && cue.line !== "auto" && cue.line !== -1)) continue;
        try {
            cue.snapToLines = false;
            cue.line = line;
            cue.lineAlign = "end";
            managed.add(cue);
        } catch { /* Read-only browser cues retain their original placement. */ }
    }
}
