#!/usr/bin/env python3
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import time
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "site-packages"))

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID

HOSTNAME = "quant.yiyeying.com"
ARGO_TOKEN_FILE = ROOT / "cloudflared" / "cert.pem"
CERT_DIR = ROOT / "deploy" / "certs"
KEY_FILE = CERT_DIR / f"{HOSTNAME}.key"
CERT_FILE = CERT_DIR / f"{HOSTNAME}.pem"
ACCOUNT_KEY_FILE = CERT_DIR / "acme-account.key"
STATE_FILE = CERT_DIR / "ddns-state.json"
SWITCH_FILE = ROOT / "deploy" / "ipv6-direct.enabled"
DNS_API = "https://api.cloudflare.com/client/v4"
ACME_DIRECTORY = "https://acme-v02.api.letsencrypt.org/directory"
PREFERRED_IPV6_FILE = ROOT / "deploy" / "preferred-ipv6.txt"
CHALLENGE_NAME = f"_acme-challenge.{HOSTNAME}"


def load_cloudflare_token() -> tuple[str, str]:
    raw = ARGO_TOKEN_FILE.read_text().strip()
    encoded = "".join(line.strip() for line in raw.splitlines() if not line.startswith("-----"))
    data = json.loads(base64.b64decode(encoded))
    return data["apiToken"], data["zoneID"]


def api_request(path: str, method: str = "GET", body: dict | None = None, token: str | None = None):
    url = DNS_API + path
    headers = {"Content-Type": "application/json", "User-Agent": "quant-agent-ipv6-ddns/1.0"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, method=method, headers=headers)
    if body is not None:
        request.data = json.dumps(body).encode()

    def open_ipv4(http_request, timeout):
        old_getaddrinfo = socket.getaddrinfo
        try:
            def ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
                return old_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
            socket.getaddrinfo = ipv4_getaddrinfo
            return urllib.request.urlopen(http_request, timeout=timeout, context=ssl.create_default_context())
        finally:
            socket.getaddrinfo = old_getaddrinfo

    def read_back_matches() -> dict | None:
        if method == "GET" or body is None:
            return None
        list_path = path.rsplit("/", 1)[0] + "?name=" + body.get("name", "")
        read_request = urllib.request.Request(DNS_API + list_path, headers=headers)
        try:
            with open_ipv4(read_request, 25) as response:
                records = json.loads(response.read().decode() or "{}").get("result", [])
        except Exception:
            return None
        for record in records:
            if all(str(record.get(key)) == str(value) for key, value in body.items() if key in {"type", "name", "content", "proxied"}):
                return record
        return None

    last_error = None
    for attempt in range(3):
        try:
            with open_ipv4(request, 25) as response:
                return response.status, json.loads(response.read().decode() or "{}")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode() or "{}")
        except Exception as error:
            last_error = error
            if matched := read_back_matches():
                return 200, {"success": True, "result": matched}
            if attempt < 2:
                time.sleep(1 + attempt)
    raise RuntimeError(f"Cloudflare API request failed: {last_error}")


def select_ipv6() -> str:
    output = subprocess.check_output(["/sbin/ifconfig", "-a"], text=True)
    route = subprocess.run(["/sbin/route", "-n", "get", "-inet6", "default"],
                           capture_output=True, text=True, check=False)
    match = re.search(r"^\s*interface:\s+(\S+)", route.stdout, re.MULTILINE)
    default_iface = match[1] if match else None
    global_unicast = ipaddress.IPv6Network("2000::/3")
    unusable = {"deprecated", "tentative", "duplicated", "detached"}
    addresses = []
    for block in re.split(r"\n(?=\w+:)", output):
        interface, _, _ = block.partition(":")
        lines = [line.strip() for line in block.splitlines()]
        if not re.fullmatch(r"en\d+", interface) or "status: active" not in lines:
            continue
        for line in lines:
            if not line.startswith("inet6 "):
                continue
            _, value, *options = line.split()
            address = ipaddress.IPv6Address(value.split("%", 1)[0])
            flags = set(options)
            if address in global_unicast and address.is_global and not unusable & flags:
                addresses.append((interface == default_iface, "temporary" not in flags,
                                  "secured" in flags, address))
    if not addresses:
        raise RuntimeError("no usable global IPv6 address on an active Ethernet or Wi-Fi interface")
    return str(max(addresses)[-1])


def ensure_aaaa(*, update_dns: bool | None = None) -> None:
    token, zone = load_cloudflare_token()
    address = select_ipv6()
    if update_dns is None:
        update_dns = SWITCH_FILE.exists()
    if not update_dns:
        print(f"IPv6 direct mode disabled; selected address {address}")
        return
    status, response = api_request(
        f"/zones/{zone}/dns_records?name={HOSTNAME}", token=token
    )
    if status != 200 or not response.get("success"):
        raise RuntimeError(f"DNS read failed: {status} {response.get('errors')}")
    records = response["result"]
    want_proxied = os.environ.get("QUANT_IPV6_PROXIED", "0") == "1"
    current = next((item for item in records if item["type"] == "AAAA"), None)
    if current and current.get("content") == address and current.get("proxied") is want_proxied:
        print(f"AAAA unchanged: {address} (proxied={want_proxied})")
        return
    body = {
        "type": "AAAA",
        "name": HOSTNAME,
        "content": address,
        "ttl": 1 if want_proxied else 60,
        "proxied": want_proxied,
        "comment": "IPv6 direct reverse proxy",
    }
    if current:
        status, response = api_request(f"/zones/{zone}/dns_records/{current['id']}", "PUT", body, token)
        action = "updated"
    else:
        tunnel = next((item for item in records if item["type"] == "CNAME" and "cfargotunnel.com" in item.get("content", "")), None)
        if tunnel:
            status, response = api_request(f"/zones/{zone}/dns_records/{tunnel['id']}", "PUT", body, token)
            action = "replaced CNAME"
        else:
            status, response = api_request(f"/zones/{zone}/dns_records", "POST", body, token)
            action = "created"
    if status not in (200, 201) or not response.get("success"):
        raise RuntimeError(f"DNS {action} failed: {status} {response.get('errors')}")
    print(f"AAAA {action}: {address}")
    result = response.get("result") or {}
    if result.get("id"):
        STATE_FILE.write_text(json.dumps({"ipv6": address, "record_id": result["id"]}, indent=2) + "\n")


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def urlopen_direct(url, data=None, headers=None, timeout=30):
    """Open ACME endpoints directly without local system proxies, falling back to IPv6 if IPv4 is reset."""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        return opener.open(request, timeout=timeout)
    except Exception:
        old_getaddrinfo = socket.getaddrinfo
        try:
            def ipv6_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
                return old_getaddrinfo(host, port, socket.AF_INET6, type, proto, flags)
            socket.getaddrinfo = ipv6_getaddrinfo
            return opener.open(request, timeout=timeout)
        finally:
            socket.getaddrinfo = old_getaddrinfo


def jwk_for(key) -> dict:
    algorithm = "ES256" if isinstance(key, ec.EllipticCurvePrivateKey) else "RS256"
    if algorithm == "ES256":
        numbers = key.public_key().public_numbers()
        return {
            "kty": "EC",
            "crv": "P-256",
            "x": b64url(numbers.x.to_bytes(32, "big")),
            "y": b64url(numbers.y.to_bytes(32, "big")),
        }
    numbers = key.public_key().public_numbers()
    return {
        "kty": "RSA",
        "n": b64url(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
        "e": b64url(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
    }


def sign_es256(key, data: bytes) -> bytes:
    der_signature = key.sign(data, ec.ECDSA(hashes.SHA256()))
    r, s = __import__("cryptography.hazmat.primitives.asymmetric.utils", fromlist=["decode_dss_signature"]).decode_dss_signature(der_signature)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def jws(payload: dict, key, nonce: str, url: str, kid: str | None = None) -> dict:
    algorithm = "ES256" if isinstance(key, ec.EllipticCurvePrivateKey) else "RS256"
    protected = {"alg": algorithm, "nonce": nonce, "url": url}
    if kid:
        protected["kid"] = kid
    else:
        protected["jwk"] = jwk_for(key)
    protected_json = json.dumps(protected, separators=(",", ":")).encode()
    payload_json = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else b""
    signing_input = b64url(protected_json).encode() + b"." + b64url(payload_json).encode()
    signature = sign_es256(key, signing_input) if algorithm == "ES256" else key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return {"protected": b64url(protected_json), "payload": b64url(payload_json), "signature": b64url(signature)}


def normalize_headers(raw_headers) -> dict[str, str]:
    return {k.lower(): v for k, v in raw_headers.items()}


def acme_request(url: str, payload: dict | None, key, nonce: str, kid: str | None = None) -> tuple[object, dict]:
    body = json.dumps(jws(payload, key, nonce, url, kid)).encode()
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/jose+json", "User-Agent": "quant-agent-ipv6-ddns/1.0"})
    try:
        with urlopen_direct(url, data=body, headers=request.headers, timeout=30) as response:
            text = response.read().decode()
            headers = normalize_headers(response.headers)
            if not text.strip():
                return {}, headers
            try:
                return json.loads(text), headers
            except json.JSONDecodeError:
                return text, headers
    except urllib.error.HTTPError as error:
        text = error.read().decode()
        headers = normalize_headers(error.headers)
        try:
            parsed = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError:
            parsed = {"detail": text}
        if isinstance(parsed, dict) and parsed.get("type", "").endswith("badNonce") and headers.get("replay-nonce"):
            return acme_request(url, payload, key, headers["replay-nonce"], kid)
        return parsed, headers


def ensure_certificate() -> None:
    CERT_DIR.mkdir(parents=True, exist_ok=True)
    if not ACCOUNT_KEY_FILE.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        ACCOUNT_KEY_FILE.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        ACCOUNT_KEY_FILE.chmod(0o600)
    else:
        key = serialization.load_pem_private_key(ACCOUNT_KEY_FILE.read_bytes(), password=None)
    with urlopen_direct(ACME_DIRECTORY, timeout=20) as response:
        directory = json.loads(response.read().decode())
    with urlopen_direct(directory["newNonce"], timeout=20) as response:
        nonce = response.headers.get("Replay-Nonce")
    result, headers = acme_request(directory["newAccount"], {"termsOfServiceAgreed": True}, key, nonce)
    kid = headers.get("location")
    nonce = headers.get("replay-nonce") or nonce
    if not kid:
        raise RuntimeError(f"ACME account failed: {result}")
    result, headers = acme_request(directory["newOrder"], {"identifiers": [{"type": "dns", "value": HOSTNAME}]}, key, nonce, kid)
    order_url = headers.get("location")
    nonce = headers.get("replay-nonce") or nonce
    if not order_url or not isinstance(result, dict):
        raise RuntimeError(f"ACME order failed: {result}")
    authorizations = result.get("authorizations", [])
    token, zone = load_cloudflare_token()
    challenge_record_ids = []
    try:
        for auth_url in authorizations:
            auth, headers = acme_request(auth_url, None, key, nonce, kid)
            nonce = headers.get("replay-nonce") or nonce
            challenge = next(item for item in auth.get("challenges", []) if item.get("type") == "dns-01")
            challenge_token = challenge["token"]
            jwk_bytes = json.dumps(jwk_for(key), separators=(",", ":"), sort_keys=True).encode()
            thumbprint = b64url(hashlib.sha256(jwk_bytes).digest())
            key_authorization = challenge_token + "." + thumbprint
            digest = hashlib.sha256(key_authorization.encode()).digest()
            txt_value = b64url(digest)
            status, response = api_request(
                f"/zones/{zone}/dns_records",
                "POST",
                {"type": "TXT", "name": CHALLENGE_NAME, "content": txt_value, "ttl": 60, "proxied": False},
                token,
            )
            if status not in (200, 201) or not response.get("success"):
                raise RuntimeError(f"DNS-01 TXT create failed: {status} {response.get('errors')}")
            challenge_record_ids.append(response["result"]["id"])
            for _ in range(30):
                status, response = api_request(
                    f"/zones/{zone}/dns_records?type=TXT&name={CHALLENGE_NAME}",
                    token=token,
                )
                if status == 200 and any(item.get("content") == txt_value for item in response.get("result", [])):
                    break
                time.sleep(2)
            else:
                raise RuntimeError("DNS-01 TXT record did not appear in Cloudflare")
            time.sleep(5)
            result, headers = acme_request(challenge["url"], {}, key, nonce, kid)
            nonce = headers.get("replay-nonce") or nonce
            for _ in range(30):
                auth, headers = acme_request(auth_url, None, key, nonce, kid)
                nonce = headers.get("replay-nonce") or nonce
                if auth.get("status") == "valid":
                    break
                if auth.get("status") == "invalid":
                    raise RuntimeError(f"DNS-01 challenge invalid: {auth}")
                time.sleep(2)
            else:
                raise RuntimeError("DNS-01 challenge timed out")
        cert_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOSTNAME)]))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOSTNAME)]), critical=False)
            .sign(cert_key, hashes.SHA256())
        )
        der = csr.public_bytes(serialization.Encoding.DER)
        finalize_url = result.get("finalize") if isinstance(result, dict) else None
        if not finalize_url:
            order, headers = acme_request(order_url, None, key, nonce, kid)
            nonce = headers.get("replay-nonce") or nonce
            finalize_url = order.get("finalize")
        result, headers = acme_request(finalize_url, {"csr": b64url(der)}, key, nonce, kid)
        nonce = headers.get("replay-nonce") or nonce
        if not isinstance(result, dict):
            order, headers = acme_request(order_url, None, key, nonce, kid)
            nonce = headers.get("replay-nonce") or nonce
            result = order
        for _ in range(30):
            order, headers = acme_request(order_url, None, key, nonce, kid)
            nonce = headers.get("replay-nonce") or nonce
            if order.get("status") == "valid" and order.get("certificate"):
                certificate_url = order["certificate"]
                break
            time.sleep(2)
        else:
            raise RuntimeError("ACME certificate issuance timed out")
        certificate, _ = acme_request(certificate_url, None, key, nonce, kid)
        if isinstance(certificate, dict):
            certificate = certificate.get("certificate", "")
        if not isinstance(certificate, str):
            certificate = certificate.decode()
        if "-----BEGIN CERTIFICATE-----" not in certificate:
            raise RuntimeError(f"ACME certificate download failed: {certificate!r}")
        KEY_FILE.write_bytes(cert_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
        CERT_FILE.write_text(certificate.rstrip() + "\n")
        KEY_FILE.chmod(0o600)
        CERT_FILE.chmod(0o644)
        print("certificate renewed")
    finally:
        for record_id in challenge_record_ids:
            api_request(f"/zones/{zone}/dns_records/{record_id}", "DELETE", token=token)


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "ddns"
    if command == "ddns":
        ensure_aaaa()
    elif command == "enable":
        ensure_aaaa(update_dns=True)
        SWITCH_FILE.touch()
    elif command == "cert":
        ensure_certificate()
    elif command == "all":
        ensure_aaaa()
        ensure_certificate()
    else:
        raise SystemExit("usage: cloudflare_ipv6.py [ddns|enable|cert|all]")


if __name__ == "__main__":
    main()
