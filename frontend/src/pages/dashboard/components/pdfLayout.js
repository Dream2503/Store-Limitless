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

/** Build cumulative top offsets so long PDFs can virtualize page elements. */
export function pdfPageOffsets(pages, gap = 24) {
    const offsets = new Array(pages.length);
    let top = 0;
    for (let index = 0; index < pages.length; index++) {
        offsets[index] = top;
        top += pages[index].height;
        if (index < pages.length - 1) top += gap;
    }
    return {offsets, height: top + 32};
}

/** Find the page intersecting a vertical position in the virtual document. */
export function pdfPageAt(pages, offsets, position) {
    if (!pages.length) return 0;
    const target = Math.max(0, Number(position) || 0);
    let low = 0;
    let high = pages.length;
    while (low < high) {
        const middle = (low + high) >>> 1;
        if (offsets[middle] + pages[middle].height < target) low = middle + 1;
        else high = middle;
    }
    return Math.min(pages.length - 1, low);
}

/**
 * Return a small window around the actual viewport. The last index is exclusive.
 * The overscan keeps fast flick-scrolls from showing blank placeholders.
 */
export function pdfVisiblePageRange(pages, offsets, scrollTop, viewportHeight, paddingTop = 0, before = 2, after = 3) {
    if (!pages.length) return {first: 0, last: 0};
    const top = Math.max(0, (Number(scrollTop) || 0) - paddingTop);
    const bottom = Math.max(top, (Number(scrollTop) || 0) + (Number(viewportHeight) || 0) - paddingTop);
    const firstVisible = pdfPageAt(pages, offsets, top);
    const lastVisible = pdfPageAt(pages, offsets, bottom);
    return {
        first: Math.max(0, firstVisible - before),
        last: Math.min(pages.length, lastVisible + after + 1),
    };
}
