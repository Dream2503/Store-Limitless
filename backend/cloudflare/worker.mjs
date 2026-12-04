// CDN Worker: tunnel registration, discovery and public share redirects.
const FRONTEND = "https://storelimitless.vercel.app";
const KEY = "current-tunnel";
const noStore = {"Cache-Control":"private, no-store, max-age=0","CDN-Cache-Control":"no-store","Referrer-Policy":"no-referrer"};
export function tunnelOrigin(value) {
  if (typeof value !== "string") return null;
  try {
    const u = new URL(value);
    if (!/^https:\/\/[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.trycloudflare\.com\/?$/i.test(value) ||
        u.protocol !== "https:" || u.username || u.password || u.port || u.pathname !== "/" || u.search || u.hash) return null;
    return u.origin;
  } catch { return null; }
}
function json(data, status=200, request) {
  const headers = new Headers(noStore);
  headers.set("Content-Type","application/json");
  headers.set("Vary","Origin");
  if (request?.headers.get("Origin") === FRONTEND) headers.set("Access-Control-Allow-Origin", FRONTEND);
  return new Response(JSON.stringify(data), {status,headers});
}
function redirect(url, request) {
  const headers = new Headers({...noStore,Location:url.href});
  const requestOrigin = request?.headers.get("Origin");
  if (requestOrigin === FRONTEND || requestOrigin === "null") headers.set("Access-Control-Allow-Origin", requestOrigin);
  headers.set("Vary","Origin");
  return new Response(null,{status:307,headers});
}
async function authorized(request, env) {
  if (!/^[a-f0-9]{64}$/.test(env.TUNNEL_REGISTRATION_KEY || "")) return false;
  const candidate = /^Bearer (.+)$/i.exec(request.headers.get("Authorization") || "")?.[1];
  if (!/^[a-f0-9]{64}$/.test(candidate || "")) return false;
  const encode = new TextEncoder();
  const a = await crypto.subtle.digest("SHA-256",encode.encode(candidate));
  const b = await crypto.subtle.digest("SHA-256",encode.encode(env.TUNNEL_REGISTRATION_KEY));
  return crypto.subtle.timingSafeEqual(a,b);
}
async function readSmallJSON(request) {
  if (!request.body) throw new Error("Missing body");
  const reader = request.body.getReader();
  const chunks=[]; let length=0;
  try {
    for (;;) {
      const {done,value}=await reader.read();
      if (done) break;
      length+=value.byteLength;
      if (length>2048) { await reader.cancel(); throw new Error("Too large"); }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const bytes=new Uint8Array(length); let offset=0;
  for(const chunk of chunks) { bytes.set(chunk,offset); offset+=chunk.length; }
  return JSON.parse(new TextDecoder().decode(bytes));
}
// One strongly consistent registry; KV only bootstraps older installations.
export class TunnelRegistry {
  constructor(ctx, env) { this.ctx=ctx; this.env=env; }
  async fetch(request) {
    if (request.method==="POST") {
      const record=await request.json();
      if (!tunnelOrigin(record.api_url)) return json({error:"Invalid origin"},400);
      await this.ctx.storage.put(KEY,record);
      return json(record);
    }
    let record=await this.ctx.storage.get(KEY);
    if (!record) record=await this.env.REGISTRY.get(KEY,{type:"json"});
    return json(record||{});
  }
}
function registry(env) {
  return env.TUNNEL_REGISTRY.get(env.TUNNEL_REGISTRY.idFromName("current"));
}
export default {
  async fetch(request,env) {
    const url=new URL(request.url);
    // Do not expose the CDN API from the retired Worker role.
    if (env.ROLE !== "cdn") return json({error:"Worker retired or unconfigured"},410,request);
    try {
      if (url.pathname==="/health") return json({ok:true,worker:"cdn",registryConfigured:/^[a-f0-9]{64}$/.test(env.TUNNEL_REGISTRATION_KEY || "")});
      if (url.pathname==="/api/register") {
        if (request.method!=="POST") return json({error:"Method not allowed"},405,request);
        if (!(await authorized(request,env))) return json({error:"Unauthorized"},401,request);
        let payload;
        try { payload=await readSmallJSON(request); } catch { return json({error:"Invalid registration body"},400,request); }
        const origin=tunnelOrigin(payload?.url);
        if (!origin) return json({error:"Invalid Quick Tunnel origin"},400,request);
        const updated_at=new Date().toISOString();
        const stored=await registry(env).fetch("https://registry.internal/",{method:"POST",body:JSON.stringify({api_url:origin,updated_at})});
        if (!stored.ok) return json({error:"Registration failed"},503,request);
        return json({ok:true,registered:true,updatedAt:updated_at},200,request);
      }
      // Share routes are React routes, not FastAPI routes. The permanent URL
      // opens the existing frontend, which discovers the tunnel for data.
      if (["GET","HEAD"].includes(request.method) && /^\/(s|f|view)\/[^/]+(?:\/.*)?$/.test(url.pathname)) {
        const target=new URL(FRONTEND); target.pathname=url.pathname; target.search=url.search; return redirect(target, request);
      }
      const stored=await registry(env).fetch("https://registry.internal/");
      if (!stored.ok) return json({error:"Registry unavailable"},503,request);
      const record=await stored.json();
      const origin=tunnelOrigin(record?.api_url);
      if (!origin) return json({error:"No backend tunnel is registered"},503,request);
      if (url.pathname==="/api/current-upstream" && request.method==="GET")
        return json({api_url:origin,updated_at:record.updated_at||null},200,request);
      // Only anonymous public reads redirect. Authenticated clients must
      // discover and connect directly; redirects can discard credentials.
      if (["GET","HEAD"].includes(request.method) && url.pathname.startsWith("/public/") && !request.headers.has("Authorization")) {
        const target=new URL(origin);target.pathname=url.pathname;target.search=url.search;return redirect(target, request);
      }
      return json({error:"Discover the direct API origin at /api/current-upstream"},409,request);
    } catch {
      return json({error:"StoreLimitless gateway unavailable"},503,request);
    }
  }
};
