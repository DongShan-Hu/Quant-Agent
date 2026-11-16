#!/usr/bin/env python3
from __future__ import annotations

import base64
import json
import socket
import ssl
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECORD_ID = json.loads((ROOT / "logs/quant-dns-backup-20261114.json").read_text())[0]["id"]
raw = (ROOT / "cloudflared/cert.pem").read_text().strip()
encoded = "".join(line.strip() for line in raw.splitlines() if not line.startswith("-----"))
data = json.loads(base64.b64decode(encoded))
body = {
    "type": "CNAME",
    "name": "quant.yiyeying.com",
    "content": "c89311e9-36d8-42a6-ba39-ddf296d1824d.cfargotunnel.com",
    "ttl": 1,
    "proxied": True,
}
url = "https://api.cloudflare.com/client/v4/zones/" + data["zoneID"] + "/dns_records/" + RECORD_ID
request = urllib.request.Request(
    url,
    method="PUT",
    data=json.dumps(body).encode(),
    headers={"Authorization": "Bearer " + data["apiToken"], "Content-Type": "application/json"},
)


def open_ipv4(http_request):
    old_getaddrinfo = socket.getaddrinfo
    try:
        def ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
            return old_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
        socket.getaddrinfo = ipv4_getaddrinfo
        return urllib.request.urlopen(http_request, timeout=20, context=ssl.create_default_context())
    finally:
        socket.getaddrinfo = old_getaddrinfo


def verify_record() -> bool:
    read_url = "https://api.cloudflare.com/client/v4/zones/" + data["zoneID"] + "/dns_records?name=quant.yiyeying.com"
    read_request = urllib.request.Request(read_url, headers=request.headers)
    try:
        with open_ipv4(read_request) as response:
            records = json.loads(response.read().decode()).get("result", [])
    except Exception:
        return False
    return any(
        record.get("type") == "CNAME"
        and record.get("content") == body["content"]
        and record.get("proxied") is True
        for record in records
    )


last_error = None
for attempt in range(3):
    try:
        with open_ipv4(request) as response:
            result = json.loads(response.read().decode())
        print("restored Cloudflare Tunnel CNAME:", result.get("success"))
        break
    except Exception as error:
        last_error = error
        print(f"rollback attempt {attempt + 1} failed: {type(error).__name__}")
        if verify_record():
            print("restored Cloudflare Tunnel CNAME: True (verified by read-back)")
            break
        time.sleep(2)
else:
    if verify_record():
        print("restored Cloudflare Tunnel CNAME: True (verified by read-back)")
    else:
        raise SystemExit(f"Cloudflare Tunnel CNAME rollback failed: {last_error}")
