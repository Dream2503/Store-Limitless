/** Fetch only the byte ranges requested by PDF.js, including the initial header. */
export const PDF_RANGE_SIZE = 256 * 1024;

export async function fetchPdfRange(url, begin, end, signal, expectedLength, etag, fetcher = fetch) {
    const response = await fetcher(url, {
        headers: {Range: `bytes=${begin}-${end - 1}`},
        signal,
        cache: "no-store",
    });
    const reject = async message => {
        try { await response.body?.cancel(); } catch { /* already closed */ }
        throw new Error(message);
    };
    if (response.status !== 206) return reject(`PDF byte range unavailable (HTTP ${response.status})`);
    const match = /^bytes (\d+)-(\d+)\/(\d+)$/i.exec(response.headers.get("Content-Range") || "");
    if (!match) return reject("Missing PDF Content-Range");
    const [, first, last, total] = match.map(Number);
    const length = total;
    if (!Number.isSafeInteger(length) || length <= 0 || first !== begin ||
        last !== Math.min(end, length) - 1 || (expectedLength != null && length !== expectedLength)) {
        return reject("PDF byte range does not match the requested document");
    }
    const currentEtag = response.headers.get("ETag");
    if (etag && currentEtag && etag !== currentEtag) return reject("PDF changed while it was open; reopen it");
    const data = new Uint8Array(await response.arrayBuffer());
    if (data.byteLength !== last - first + 1) throw new Error("Incomplete PDF byte range");
    return {data, length, etag: currentEtag};
}

export async function openPdfRangeTransport(pdfjs, url, controller, onError, initialRange = null) {
    const signal = controller.signal;
    const first = initialRange || await fetchPdfRange(url, 0, PDF_RANGE_SIZE, signal);
    if (signal.aborted) throw new DOMException("PDF closed", "AbortError");
    const transport = new pdfjs.PDFDataRangeTransport(first.length, first.data, true);
    let failed = false;
    transport.requestDataRange = (begin, end) => {
        if (signal.aborted || failed) return;
        void fetchPdfRange(url, begin, end, signal, first.length, first.etag)
            .then(({data}) => {
                if (!signal.aborted && !failed) transport.onDataRange(begin, data);
            })
            .catch(error => {
                if (!signal.aborted && !failed) {
                    failed = true;
                    onError(error);
                    controller.abort();
                }
            });
    };
    transport.abort = () => controller.abort();
    return transport;
}
