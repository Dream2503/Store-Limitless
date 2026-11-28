import { test } from "node:test";
import assert from "node:assert/strict";
import worker,{tunnelOrigin,davDestination} from "./worker.mjs";

const tunnel="https://example.trycloudflare.com";
const cdn="https://cdn.storelimitless.workers.dev";
const env={ROLE:"cdn",REGISTRY:{get:async()=>({api_url:tunnel,updated_at:"now"})}};
test("strict tunnel origin",()=>{
  assert.equal(tunnelOrigin(tunnel),tunnel);
  for(const bad of ["https://user@example.trycloudflare.com","https://example.trycloudflare.com.evil.com","http://example.trycloudflare.com",tunnel+"/other",tunnel+":443","https://a.b.trycloudflare.com"]) assert.equal(tunnelOrigin(bad),null);
});
test("DAV root destination",()=>{
  assert.equal(davDestination("https://webdav.storelimitless.workers.dev/Movies/A%20B.mkv",tunnel),tunnel+"/webdav/Movies/A%20B.mkv");
  assert.throws(()=>davDestination("https://evil.example/file",tunnel));
});
test("share links go to the frontend, even without an origin",async()=>{
  const response=await worker.fetch(new Request(cdn+"/s/example"),{ROLE:"cdn"});
  assert.equal(response.status,307);
  assert.equal(response.headers.get("location"),"https://storelimitless.vercel.app/s/example");
});
test("discovery and direct public media redirect",async()=>{
  const discovery=await worker.fetch(new Request(cdn+"/api/current-upstream"),env);
  assert.equal((await discovery.json()).api_url,tunnel);
  const media=await worker.fetch(new Request(cdn+"/public/stream/example?x=1"),env);
  assert.equal(media.headers.get("location"),tunnel+"/public/stream/example?x=1");
});
test("never redirect an authenticated mutation",async()=>{
  const response=await worker.fetch(new Request(cdn+"/auth/login",{method:"POST",body:"{}"}),env);
  assert.equal(response.status,409);
});
test("registration fails closed without the configured secret",async()=>{
  const response=await worker.fetch(new Request(cdn+"/api/register",{method:"POST",body:"{}"}),env);
  assert.equal(response.status,401);
});
