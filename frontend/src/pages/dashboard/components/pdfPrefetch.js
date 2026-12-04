/** Prepare PDF pages continuously, retaining the worker's downloaded byte
 * ranges but not allocating offscreen page canvases. Foreground renders never
 * wait for the background queue. Only one background page is in flight.
 */
export function createPdfPrefetch(document, {
    onPageSize = () => {},
    onProgress = () => {},
    defer = callback => setTimeout(callback, 0),
} = {}) {
    const total = document.numPages;
    const ready = new Set();
    const failed = new Set();
    const foreground = new Map();
    let priority = 1, cursor = 1;
    let started = false, closed = false, scheduled = false, busy = false;
    let state = "opening";

    function progress() {
        if (!closed) onProgress({ready: ready.size, total, state});
    }
    function available(number) {
        return number >= 1 && number <= total && !ready.has(number) && !failed.has(number);
    }
    function choosePage() {
        if (available(priority)) return priority;
        if (available(priority + 1)) return priority + 1;
        while (cursor <= total && !available(cursor)) cursor++;
        return cursor <= total ? cursor : null;
    }
    function canRun() {
        return !closed && started && !busy && !foreground.size && state === "loading";
    }
    function schedule() {
        if (!canRun() || scheduled) return;
        scheduled = true;
        defer(() => {
            scheduled = false;
            if (canRun()) void run();
        });
    }
    async function run() {
        const number = choosePage();
        if (number === null) {
            state = "finishing";
            progress();
            try {
                // Page preparation may leave unused PDF objects or attachments
                // unfetched. Fetch the remaining ranges once, then release
                // the returned byte array; PDF.js owns its own range cache.
                await document.getData();
                if (!closed) state = "complete";
            } catch {
                if (!closed) state = "incomplete";
            }
            progress();
            return;
        }
        busy = true;
        let page = null;
        try {
            page = await document.getPage(number);
            if (closed) return;
            onPageSize(number, page);
            // getPage alone reads metadata, not actual content/resources.
            await page.getOperatorList({intent: "display"});
            if (closed) return;
            ready.add(number);
            failed.delete(number);
        } catch {
            if (!closed && !ready.has(number)) failed.add(number);
        } finally {
            if (!closed && page && !foreground.has(number)) {
                // Release decoded offscreen resources, not downloaded ranges.
                try { page.cleanup(); } catch { /* PDF.js may still own it */ }
            }
            busy = false;
            if (!closed) {
                progress();
                schedule();
            }
        }
    }
    return {
        setPriority(number) {
            if (closed) return;
            priority = Math.max(1, Math.min(total, number));
            schedule();
        },
        beginForeground(number) {
            if (closed) return () => {};
            foreground.set(number, (foreground.get(number) || 0) + 1);
            let ended = false;
            return (rendered, cancelled = false) => {
                if (ended || closed) return;
                ended = true;
                const remaining = (foreground.get(number) || 1) - 1;
                if (remaining) foreground.set(number, remaining);
                else foreground.delete(number);
                if (rendered) {
                    ready.add(number);
                    failed.delete(number);
                }
                if (!cancelled && !started) {
                    started = true;
                    state = "loading";
                }
                progress();
                schedule();
            };
        },
        close() { closed = true; foreground.clear(); },
    };
}
