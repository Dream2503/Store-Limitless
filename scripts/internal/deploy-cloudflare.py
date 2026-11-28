"""Deploy the CDN and DAV Workers via Cloudflare's documented multipart API."""
import json
import os
import secrets
import urllib.request
import urllib.error
from pathlib import Path
import runpy

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = os.getenv("CLOUDFLARE_ACCOUNT_ID", "2df465f0d79bee90d527cb3c0aeeb30a")
NAMESPACE = os.getenv("CLOUDFLARE_KV_NAMESPACE_ID", "fdfbdc22712b4cc8bf89f014126f0321")
API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN")
REGISTER_TOKEN = os.getenv("STORELIMITLESS_PROXY_TOKEN")
if not REGISTER_TOKEN:
    local = ROOT / "core" / "utils" / "env.py"
    if local.is_file():
        REGISTER_TOKEN = runpy.run_path(str(local)).get("STORELIMITLESS_PROXY_TOKEN")
if not API_TOKEN or not REGISTER_TOKEN:
    raise SystemExit("Set CLOUDFLARE_API_TOKEN and configure STORELIMITLESS_PROXY_TOKEN in the environment or local core/utils/env.py.")
BASE = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}"
SOURCE = (ROOT / "cloudflare" / "worker.mjs").read_bytes()

def api(method, path, body=None, content_type="application/json"):
    request = urllib.request.Request(BASE + path, method=method, data=body,
        headers={"Authorization": "Bearer " + API_TOKEN, "Content-Type": content_type})
    try:
        with urllib.request.urlopen(request, timeout=60) as result:
            payload = json.load(result)
    except urllib.error.HTTPError as error:
        raise SystemExit(f"Cloudflare {method} {path}: HTTP {error.code}") from None
    if not payload.get("success"):
        raise SystemExit(f"Cloudflare {method} {path} did not succeed")
    return payload.get("result")

if api("GET", "/workers/subdomain").get("subdomain") != "storelimitless":
    raise SystemExit("Expected the account's Workers subdomain to be storelimitless.")
for role in ("cdn", "webdav"):
    bindings = [
        {"type":"kv_namespace", "name":"REGISTRY", "namespace_id":NAMESPACE},
        {"type":"plain_text", "name":"ROLE", "text":role},
    ]
    if role == "cdn":
        bindings.append({"type":"secret_text","name":"STORELIMITLESS_PROXY_TOKEN","text":REGISTER_TOKEN})
    metadata = {"main_module":"worker.mjs","compatibility_date":"2026-11-28","bindings":bindings}
    boundary = secrets.token_hex(24)
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"metadata\"\r\nContent-Type: application/json\r\n\r\n".encode()
        + json.dumps(metadata).encode() + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"worker.mjs\"; filename=\"worker.mjs\"\r\nContent-Type: application/javascript+module\r\n\r\n".encode()
        + SOURCE + f"\r\n--{boundary}--\r\n".encode())
    api("PUT", f"/workers/scripts/{role}", body, f"multipart/form-data; boundary={boundary}")
    api("POST", f"/workers/scripts/{role}/subdomain", json.dumps({"enabled":True,"previews_enabled":False}).encode())
    print(f"Deployed https://{role}.storelimitless.workers.dev")
