/** Upload bytes are acknowledged storage payload, not attempted HTTP traffic. */
export function uploadPercent(confirmed, total, complete = false) {
    if (complete) return 100;
    if (!Number.isFinite(confirmed) || !Number.isFinite(total) || total <= 0) return 0;
    return Math.max(0, Math.min(99.9, confirmed * 100 / total));
}
export function displayPercent(percent, digits = 1) {
    const safe = Number.isFinite(percent) ? Math.max(0, Math.min(100, percent)) : 0;
    // Floor instead of rounding 99.9% up to 100% on integer displays.
    const scale = 10 ** digits;
    return (Math.floor(safe * scale + 1e-8) / scale).toFixed(digits);
}
