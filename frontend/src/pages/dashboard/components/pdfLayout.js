/** Geometry-only PDF layout. No canvas or image decoding is needed here. */
export async function readPdfPageSizes(documentProxy, isCancelled = () => false) {
    const sizes = new Array(documentProxy.numPages);
    let next = 0;
    // Bound outstanding page metadata requests for large remote documents.
    async function worker() {
        while (!isCancelled() && next < sizes.length) {
            const index = next++;
            const page = await documentProxy.getPage(index + 1);
            if (isCancelled()) return;
            const {width, height} = page.getViewport({scale: 1});
            if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
                throw new Error("Invalid dimensions for PDF page " + (index + 1));
            }
            sizes[index] = {width, height};
        }
    }
    await Promise.all(Array.from({length: Math.min(4, sizes.length)}, worker));
    return isCancelled() ? null : sizes;
}

export function pdfLayout(sizes, contentWidth, zoom = 1) {
    const available = Math.max(0, Math.floor(contentWidth));
    const widest = sizes.reduce((max, page) => Math.max(max, page.width), 0);
    if (!widest || !available) return null;
    const fitScale = available / widest;
    const multiplier = Math.max(0.25, Math.min(3, zoom));
    const scale = fitScale * multiplier;
    return {
        scale,
        width: Math.max(available, Math.ceil(widest * scale - 1e-7)),
        pages: sizes.map(page => ({
            width: Math.min(widest * scale, page.width * scale),
            height: page.height * scale,
        })),
    };
}
