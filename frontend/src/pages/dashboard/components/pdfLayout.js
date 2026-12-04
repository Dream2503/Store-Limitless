/** Page geometry is read on demand. Unseen pages never widen the scroll surface. */
export async function readPdfPageSize(documentProxy, pageNumber) {
    const page = await documentProxy.getPage(pageNumber);
    return pageSize(page);
}

export function pageSize(page) {
    const {width, height} = page.getViewport({scale: 1});
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
        throw new Error("Invalid PDF page dimensions");
    }
    return {width, height};
}

export function pdfLayout(sizes, contentWidth, zoom = 1) {
    const available = Math.max(0, Math.floor(contentWidth));
    const fallback = sizes.find(Boolean);
    if (!fallback || !available) return null;
    const multiplier = Math.max(0.25, Math.min(3, zoom));
    const width = available * multiplier;
    return {
        width: Math.max(available, Math.ceil(width)),
        pages: sizes.map(size => {
            const actual = size || fallback;
            return {width, height: width * actual.height / actual.width};
        }),
    };
}
