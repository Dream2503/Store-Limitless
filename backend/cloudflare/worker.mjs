// Shared Worker module. Deploy as cdn and webdav with the same REGISTRY binding.
const FRONTEND = "https://storelimitless.vercel.app";
const CDN = "https://cdn.storelimitless.workers.dev";
const DAV = "https://webdav.storelimitless.workers.dev";
const KEY = "current-tunnel";
const noStore = {"Cache-Control":"private, no-store, max-age=0","CDN-Cache-Control":"no-store","Referrer-Policy":"no-referrer"};
const davMethods = new Set(["OPTIONS","PROPFIND","GET","HEAD","PUT","MKCOL","DELETE","MOVE","COPY","PROPPATCH"]);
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
export function davDestination(value, tunnel) {
  if (!value) return null;
  if (!value.startsWith("/") && !value.startsWith("https://")) throw new Error("Invalid destination");
  const url = new URL(value,DAV);
  if (url.origin !== DAV || url.username || url.password || url.search || url.hash) throw new Error("Invalid destination");
  const target = new URL(tunnel);
  target.pathname = "/webdav" + url.pathname;
  return target.href;
}
async function handleDAV(request, env, url, origin) {
  if (!davMethods.has(request.method)) return new Response(null,{status:405,headers:{...noStore,Allow:[...davMethods].join(", ")}});
  const target = new URL(origin);
  target.pathname = "/webdav" + url.pathname;
  target.search = url.search;
  const headers = new Headers(request.headers);
  for (const name of ["host","forwarded","x-forwarded-host","x-forwarded-proto","x-storelimitless-dav-root"]) headers.delete(name);
  headers.set("X-StoreLimitless-DAV-Root","1");
  if (headers.has("Destination")) {
    try { headers.set("Destination",davDestination(headers.get("Destination"),origin)); }
    catch { return json({error:"Destination must be on this WebDAV server"},502); }
  }
  const response = await fetch(target.href,{method:request.method,headers,
    body:["GET","HEAD"].includes(request.method)?undefined:request.body,
    redirect:"manual",cache:"no-store"});
  if (response.status>=300 && response.status<400 && response.status!==304)
    return json({error:"Unexpected upstream redirect"},502);
  const output = new Headers(response.headers);
  for(const [key,value] of Object.entries(noStore)) output.set(key,value);
  return new Response(response.body,{status:response.status,headers:output});
}
export default {
  async fetch(request,env) {
    const url=new URL(request.url);
    const isDAV=env.ROLE==="webdav";
    try {
      if (!isDAV && url.pathname==="/health") return json({ok:true,worker:"cdn",registryConfigured:/^[a-f0-9]{64}$/.test(env.TUNNEL_REGISTRATION_KEY || "")});
      if (!isDAV && url.pathname==="/api/register") {
        if (request.method!=="POST") return json({error:"Method not allowed"},405,request);
        if (!(await authorized(request,env))) return json({error:"Unauthorized"},401,request);
        let payload;
        try { payload=await readSmallJSON(request); } catch { return json({error:"Invalid registration body"},400,request); }
        const origin=tunnelOrigin(payload?.url);
        if (!origin) return json({error:"Invalid Quick Tunnel origin"},400,request);
        const updated_at=new Date().toISOString();
        await env.REGISTRY.put(KEY,JSON.stringify({api_url:origin,updated_at}));
        return json({ok:true,registered:true,updatedAt:updated_at},200,request);
      }
      // Share routes are React routes, not FastAPI routes. The permanent URL
      // opens the existing frontend, which discovers the tunnel for data.
      if (!isDAV && ["GET","HEAD"].includes(request.method) && /^\/(s|f|view)\/[^/]+(?:\/.*)?$/.test(url.pathname)) {
        const target=new URL(FRONTEND); target.pathname=url.pathname; target.search=url.search; return redirect(target, request);
      }
      const record=await env.REGISTRY.get(KEY,{type:"json"});
      const origin=tunnelOrigin(record?.api_url);
      if (!origin) return json({error:"No backend tunnel is registered"},503,request);
      if (isDAV) return await handleDAV(request,env,url,origin);
      if (url.pathname==="/api/current-upstream" && request.method==="GET")
        return json({api_url:origin,updated_at:record.updated_at||null,webdav_url:DAV,gnome_dav_url:"davs://webdav.storelimitless.workers.dev"},200,request);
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
