/** Single-level, area-proportional treemap with bounded visual complexity. */
export function groupTreemapItems(items, limit = 12, minShare = .012) {
    const sorted = items.filter(item => Number.isFinite(item.size) && item.size > 0)
        .slice().sort((a,b) => b.size - a.size);
    const total = sorted.reduce((sum,item) => sum + item.size,0);
    if (sorted.length <= 2) return sorted;
    const visible = sorted.filter((item,index) => index < Math.max(1,limit-1)
        && (index === 0 || item.size / total >= minShare));
    const remaining = sorted.slice(visible.length);
    if (remaining.length === 1 && visible.length < limit) return [...visible,...remaining];
    if (!remaining.length) return visible;
    return [...visible,{
        kind:"other", key:"other-items", name:"Other items",
        size:remaining.reduce((sum,item) => sum + item.size,0),
        items:remaining
    }];
}

/** Split along the longer axis, choosing a partition close to half the area.
 * Every rectangle retains its exact share of the area (before visual gutters).
 */
export function layoutTreemapTiles(items, width, height) {
    if (!(width > 0 && height > 0)) return [];
    const output = [];
    function split(entries,x,y,w,h) {
        if (!entries.length) return;
        if (entries.length === 1) {
            output.push({item:entries[0],x,y,width:w,height:h});
            return;
        }
        const total = entries.reduce((sum,item) => sum + item.size,0);
        let cut = 1, sum = entries[0].size;
        while (cut < entries.length - 1 &&
               Math.abs(total/2 - (sum+entries[cut].size)) < Math.abs(total/2-sum)) {
            sum += entries[cut++].size;
        }
        const fraction = sum / total;
        if (w >= h) {
            const length = w*fraction;
            split(entries.slice(0,cut),x,y,length,h);
            split(entries.slice(cut),x+length,y,w-length,h);
        } else {
            const length = h*fraction;
            split(entries.slice(0,cut),x,y,w,length);
            split(entries.slice(cut),x,y+length,w,h-length);
        }
    }
    split(items.filter(item => Number.isFinite(item.size) && item.size > 0),0,0,width,height);
    return output;
}
