"""Deploy the CDN Worker via Cloudflare's documented multipart API."""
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
local = ROOT / "core" / "utils" / "env.py"
secret_key = runpy.run_path(str(local)).get("SECRET_KEY") if local.is_file() else None
if not API_TOKEN or not isinstance(secret_key, str) or not secret_key:
    raise SystemExit("CLOUDFLARE_API_TOKEN and SECRET_KEY in core/utils/env.py are required.")
derive_registration_key = runpy.run_path(str(ROOT / "core" / "registration_auth.py"))["derive_registration_key"]
REGISTER_TOKEN = derive_registration_key(secret_key)
del secret_key
BASE = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}"
SOURCE = (ROOT / "backend" / "cloudflare" / "worker.mjs").read_bytes()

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
for role in ("cdn",):
    bindings = [
        {"type":"kv_namespace", "name":"REGISTRY", "namespace_id":NAMESPACE},
        {"type":"plain_text", "name":"ROLE", "text":role},
    ]
    if role == "cdn":
        bindings.append({"type":"secret_text","name":"TUNNEL_REGISTRATION_KEY","text":REGISTER_TOKEN})
    bindings.append({"type":"durable_object_namespace","name":"TUNNEL_REGISTRY","class_name":"TunnelRegistry"})
    metadata = {"main_module":"worker.mjs","compatibility_date":"2026-11-29","bindings":bindings}
    scripts = api("GET", "/workers/scripts")
    existing = next((script for script in scripts if script.get("id") == role), {})
    tag = existing.get("migration_tag")
    if tag != "tunnel-registry-v1":
        migration = {"new_tag":"tunnel-registry-v1","new_sqlite_classes":["TunnelRegistry"]}
        if tag:
            migration["old_tag"] = tag
        metadata["migrations"] = migration
    boundary = secrets.token_hex(24)
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"metadata\"\r\nContent-Type: application/json\r\n\r\n".encode()
        + json.dumps(metadata).encode() + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"worker.mjs\"; filename=\"worker.mjs\"\r\nContent-Type: application/javascript+module\r\n\r\n".encode()
        + SOURCE + f"\r\n--{boundary}--\r\n".encode())
    api("PUT", f"/workers/scripts/{role}", body, f"multipart/form-data; boundary={boundary}")
    api("POST", f"/workers/scripts/{role}/subdomain", json.dumps({"enabled":True,"previews_enabled":False}).encode())
    print(f"Deployed https://{role}.storelimitless.workers.dev")
