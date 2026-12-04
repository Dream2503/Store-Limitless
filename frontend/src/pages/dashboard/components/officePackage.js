/** Local OOXML ZIP reader. Only package parts explicitly requested by a viewer are inflated. */
const MAX_ARCHIVE = 160 * 1024 * 1024;
const MAX_PART = 64 * 1024 * 1024;
const MAX_EXPANDED = 256 * 1024 * 1024;
const decoder = new TextDecoder("utf-8");
export const children = (node, name) => Array.from(node?.children || []).filter(n => !name || n.localName === name);
export const child = (node, name) => children(node, name)[0] || null;
export const descendants = (node, name) => Array.from(node?.getElementsByTagNameNS("*", name) || []);
export const attr = (node, name) => node?.getAttribute(name) ?? Array.from(node?.attributes || []).find(a => a.localName === name)?.value ?? null;
export const relationshipId = node => node?.getAttributeNS("http://schemas.openxmlformats.org/officeDocument/2006/relationships", "id") || node?.getAttribute("r:id");
export function packagePath(base, target) {
    if (!target || /^[a-z][a-z0-9+.-]*:/i.test(target) || target.startsWith("//") || target.includes("\\")) return null;
    const stack = target.startsWith("/") ? [] : base.split("/").slice(0, -1);
    for (const part of target.split("/")) {
        if (!part || part === ".") continue;
        if (part === "..") { if (!stack.length) return null; stack.pop(); }
        else stack.push(part);
    }
    return stack.join("/");
}
export class OfficePackage {
    constructor(buffer) {
        if (buffer.byteLength > MAX_ARCHIVE || buffer.byteLength < 22) throw Error("Office preview requires a valid ZIP package under 160 MiB.");
        this.bytes = new Uint8Array(buffer);
        this.view = new DataView(buffer);
        this.parts = new Map();
        this.urls = new Map();
        this.xmlCache = new Map();
        this.expanded = 0;
        this.closed = false;
        const u16 = i => this.view.getUint16(i, true), u32 = i => this.view.getUint32(i, true);
        let end = this.bytes.length - 22;
        while (end >= Math.max(0, this.bytes.length - 65557) && (u32(end) !== 0x06054b50 || end + 22 + u16(end + 20) !== this.bytes.length)) end--;
        if (end < 0 || end < this.bytes.length - 65557 || u16(end + 4) || u16(end + 6)) throw Error("Unsupported Office ZIP format.");
        const count = u16(end + 10), size = u32(end + 12);
        let pos = u32(end + 16);
        if (count === 65535 || count > 30000 || pos + size > end) throw Error("Unsupported Office ZIP directory.");
        for (let i = 0; i < count; i++) {
            if (pos + 46 > end || u32(pos) !== 0x02014b50) throw Error("Invalid Office ZIP directory.");
            const flags = u16(pos + 8), method = u16(pos + 10), compressed = u32(pos + 20), length = u32(pos + 24);
            const nameLength = u16(pos + 28), extra = u16(pos + 30), comment = u16(pos + 32), offset = u32(pos + 42);
            const next = pos + 46 + nameLength + extra + comment;
            if (next > end) throw Error("Invalid Office ZIP entry.");
            const name = decoder.decode(this.bytes.subarray(pos + 46, pos + 46 + nameLength));
            this.parts.set(name, {flags, method, compressed, length, offset});
            pos = next;
        }
    }
    async part(name) {
        const p = this.parts.get(name);
        if (!p || this.closed) return null;
        if (p.flags & 1 || ![0,8].includes(p.method) || p.length > MAX_PART) throw Error("Unsupported or oversized Office package part.");
        this.expanded += p.length;
        if (this.expanded > MAX_EXPANDED) throw Error("Office preview exceeded its memory safety limit.");
        const {offset} = p;
        if (offset + 30 > this.bytes.length || this.view.getUint32(offset,true) !== 0x04034b50) throw Error("Invalid Office ZIP header.");
        const start = offset + 30 + this.view.getUint16(offset+26,true) + this.view.getUint16(offset+28,true);
        if (start + p.compressed > this.bytes.length) throw Error("Truncated Office package.");
        const data = this.bytes.subarray(start,start+p.compressed);
        if (p.method === 0) {
            if (data.length !== p.length) throw Error("Invalid stored ZIP entry.");
            return data;
        }
        if (typeof DecompressionStream === "undefined") throw Error("This browser cannot decompress Office files. Use Open with.");
        const reader = new Blob([data]).stream().pipeThrough(new DecompressionStream("deflate-raw")).getReader();
        const result = new Uint8Array(p.length);
        let used = 0;
        try {
            for (;;) {
                const {done,value}=await reader.read();
                if (done) break;
                if (this.closed || used + value.length > result.length) throw Error("Invalid Office ZIP expansion.");
                result.set(value,used); used += value.length;
            }
        } finally { await reader.cancel().catch(()=>{}); reader.releaseLock(); }
        if (used !== result.length) throw Error("Truncated Office ZIP entry.");
        return result;
    }
    async xml(name) {
        if(this.xmlCache.has(name)) return this.xmlCache.get(name);
        const pending=this.readXml(name);
        this.xmlCache.set(name,pending);
        try {return await pending;} catch(error) {this.xmlCache.delete(name);throw error;}
    }
    async readXml(name) {
        const bytes=await this.part(name);
        if (!bytes) return null;
        const source=decoder.decode(bytes);
        if (/<!DOCTYPE|<!ENTITY/i.test(source)) throw Error("Unsupported XML declaration.");
        const doc=new DOMParser().parseFromString(source,"application/xml");
        if (doc.getElementsByTagName("parsererror").length) throw Error("Invalid Office XML.");
        return doc.documentElement;
    }
    async relationships(name) {
        const split=name.lastIndexOf("/");
        const xml=await this.xml(name.slice(0,split+1)+"_rels/"+name.slice(split+1)+".rels");
        const result=new Map();
        for (const r of children(xml,"Relationship")) {
            if (attr(r,"TargetMode")==="External") continue;
            const path=packagePath(name,attr(r,"Target"));
            if (path) result.set(attr(r,"Id"),path);
        }
        return result;
    }
    async image(name) {
        if (!name || this.closed) return null;
        if (this.urls.has(name)) return this.urls.get(name);
        const mime={png:"image/png",jpg:"image/jpeg",jpeg:"image/jpeg",gif:"image/gif",webp:"image/webp",bmp:"image/bmp"}[name.split(".").pop().toLowerCase()];
        if (!mime) return null; // Never execute embedded SVG, HTML or other active content.
        const data=await this.part(name);
        if (!data || this.closed) return null;
        const url=URL.createObjectURL(new Blob([data],{type:mime}));
        if (this.urls.has(name)) { URL.revokeObjectURL(url); return this.urls.get(name); }
        this.urls.set(name,url);
        return url;
    }
    close() {
        this.closed=true;
        for (const url of this.urls.values()) URL.revokeObjectURL(url);
        this.urls.clear();
        this.xmlCache.clear();
    }
}
export async function fetchOfficePackage(url, signal) {
    const response=await fetch(url,{signal,cache:"no-store"});
    if (!response.ok) throw Error("Could not load Office file (HTTP "+response.status+").");
    if (Number(response.headers.get("Content-Length")) > MAX_ARCHIVE) { await response.body?.cancel(); throw Error("Office file is too large for preview. Use Open with."); }
    if (!response.body) throw Error("Office download stream unavailable.");
    const reader=response.body.getReader(), chunks=[];
    let length=0;
    try {
        for (;;) {
            const {done,value}=await reader.read();
            if (done) break;
            length+=value.length;
            if (length>MAX_ARCHIVE) throw Error("Office file is too large for preview. Use Open with.");
            chunks.push(value);
        }
    } finally { await reader.cancel().catch(()=>{}); reader.releaseLock(); }
    const bytes=new Uint8Array(length); let pos=0;
    for (const chunk of chunks) {bytes.set(chunk,pos);pos+=chunk.length;}
    return new OfficePackage(bytes.buffer);
}
