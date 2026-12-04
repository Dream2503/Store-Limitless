/** Display hints only: never use stored descriptions to authorize a seek or
 * allocate PDF pages. The loaded player/document remains authoritative. */
export function storedDuration(description) {
    const match = /^(~)?(\d{2,}):([0-5]\d):([0-5]\d)$/.exec(String(description ?? "").trim());
    if (!match) return null;
    const seconds = Number(match[2])*3600 + Number(match[3])*60 + Number(match[4]);
    return Number.isSafeInteger(seconds) && seconds > 0 ? {seconds, estimated: Boolean(match[1])} : null;
}
export function storedPageCount(description) {
    const match = /^(\d+|\d{1,3}(?:,\d{3})+) pages?$/i.exec(String(description ?? "").trim());
    if (!match) return 0;
    const count = Number(match[1].replaceAll(",", ""));
    return Number.isSafeInteger(count) && count > 0 ? count : 0;
}
export function previewLoadingHint(kind, description) {
    if (kind === "pdf") {
        const count = storedPageCount(description);
        return count ? "0 / " + count + " pages" : "";
    }
    if (kind === "video" || kind === "audio") {
        const duration = storedDuration(description);
        return duration ? "0:00 / " + String(description).trim() : "";
    }
    return "";
}
export function previewMetadataHint({fileId, publicToken, privateFile, publicFile, navigationEntry, routeHint}) {
    if (publicToken) {
        if (publicFile) return publicFile;
        return routeHint?.shareId === publicToken ? routeHint : null;
    }
    if (privateFile) return privateFile;
    if (navigationEntry && String(navigationEntry.id) === String(fileId)) return navigationEntry;
    return routeHint?.id != null && String(routeHint.id) === String(fileId) ? routeHint : null;
}
