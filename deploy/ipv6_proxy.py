#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import asyncio.selector_events
import os
import socket
import sys
from contextlib import asynccontextmanager
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "site-packages"))

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

def configured_upstream() -> str:
    raw = os.environ.get("QUANT_IPV6_UPSTREAM", "http://127.0.0.1:8765").strip().rstrip("/")
    if not raw.startswith(("http://", "https://")):
        raise SystemExit(f"invalid QUANT_IPV6_UPSTREAM: {raw}")
    return raw


UPSTREAM = configured_upstream()
CERT_DIR = ROOT / "deploy" / "certs"
CERT_FILE = CERT_DIR / "quant.yiyeying.com.pem"
KEY_FILE = CERT_DIR / "quant.yiyeying.com.key"
CLOUDFLARE_CERT_FILE = CERT_DIR / "cloudflare-origin.pem"
CLOUDFLARE_KEY_FILE = CERT_DIR / "cloudflare-origin.key"
_MTU_CLAMP_INSTALLED = False
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


def filtered_headers(headers) -> list[tuple[str, str]]:
    return [
        (key.decode("latin-1"), value.decode("latin-1"))
        for key, value in headers.raw
        if key.decode("latin-1").lower() not in HOP_BY_HOP
    ]


def proxy_request_headers(headers: Headers) -> list[tuple[str, str]]:
    return [
        (key, value)
        for key, value in filtered_headers(headers)
        if key.lower() != "host"
    ]


def proxy_response_headers(headers: Headers, *, streaming: bool = False) -> list[tuple[str, str]]:
    excluded = {"date", "server"}
    if streaming:
        excluded.add("content-length")
    return [
        (key, value)
        for key, value in filtered_headers(headers)
        if key.lower() not in excluded
    ]


async def read_raw(upstream: httpx.Response) -> bytes:
    chunks = []
    try:
        async for chunk in upstream.aiter_raw():
            chunks.append(chunk)
    finally:
        await upstream.aclose()
    return b"".join(chunks)


async def open_upstream(request: Request) -> httpx.Response:
    """Forward the incoming HTTP request to the local cockpit upstream without system proxies."""
    url = httpx.URL(path=request.url.path, query=request.url.query.encode("utf-8"))
    headers = proxy_request_headers(request.headers)
    headers.append(("x-forwarded-proto", "https"))
    headers.append(("x-forwarded-host", request.headers.get("host", "quant.yiyeying.com")))
    if request.client and request.client.host:
        headers.append(("x-forwarded-for", request.client.host))
    client: httpx.AsyncClient = request.app.state.client
    return await client.send(
        client.build_request(request.method, url, headers=headers, content=request.stream()),
        stream=True,
    )


async def proxy_http(request: Request) -> Response:
    upstream = await open_upstream(request)
    response_headers = proxy_response_headers(upstream.headers)
    return Response(
        await read_raw(upstream),
        status_code=upstream.status_code,
        headers=dict(response_headers),
        media_type=upstream.headers.get("content-type"),
    )


async def stream_http(request: Request) -> Response:
    upstream = await open_upstream(request)
    response_headers = proxy_response_headers(upstream.headers, streaming=True)

    async def body_stream():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()

    return StreamingResponse(
        body_stream(),
        status_code=upstream.status_code,
        headers=dict(response_headers),
        media_type=upstream.headers.get("content-type"),
    )


async def proxy_ws(websocket: WebSocket) -> None:
    path = websocket.url.path
    if websocket.url.query:
        path += "?" + websocket.url.query
    await websocket.accept()
    headers = proxy_request_headers(websocket.headers)
    upstream_url = configured_upstream()
    async with httpx.AsyncClient(base_url=upstream_url, timeout=None, trust_env=False) as ws_client:
        async with ws_client.stream("GET", path, headers=headers) as probe:
            if probe.status_code != 101:
                await websocket.close(code=1011)
                return
    queue: asyncio.Queue[bytes | str | None] = asyncio.Queue()

    async def client_to_upstream() -> None:
        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    await queue.put(None)
                    return
                if text := message.get("text"):
                    await queue.put(text)
                if data := message.get("bytes"):
                    await queue.put(data)
        except Exception:
            await queue.put(None)

    async def upstream_to_client() -> None:
        import websockets

        upstream_url = configured_upstream().replace("http://", "ws://").replace("https://", "wss://") + path
        try:
            async with websockets.connect(upstream_url, extra_headers=headers) as upstream:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    await upstream.send(item)
                    message = await upstream.recv()
                    if isinstance(message, bytes):
                        await websocket.send_bytes(message)
                    else:
                        await websocket.send_text(message)
        except WebSocketDisconnect:
            return
        except Exception:
            try:
                await websocket.close(code=1011)
            except Exception:
                pass

    sender = asyncio.create_task(client_to_upstream())
    receiver = asyncio.create_task(upstream_to_client())
    await asyncio.gather(sender, receiver, return_exceptions=True)


@asynccontextmanager
async def lifespan(app: Starlette):
    # Create the upstream HTTP client inside the active event loop with trust_env=False
    # so macOS system proxies (e.g. 127.0.0.1:12451) never hijack 127.0.0.1:8765.
    app.state.client = httpx.AsyncClient(
        base_url=configured_upstream(),
        timeout=None,
        follow_redirects=False,
        trust_env=False,
        # Authentication cookies belong to the requesting browser.
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())),
    )
    try:
        yield
    finally:
        await app.state.client.aclose()


app = Starlette(
    lifespan=lifespan,
    routes=[
        Route("/api/stream", stream_http, methods=["GET"]),
        Route("/{path:path}", proxy_http, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]),
        WebSocketRoute("/{path:path}", proxy_ws),
    ],
)


def configured_port() -> int:
    raw = os.environ.get("QUANT_IPV6_PROXY_PORT", "443")
    try:
        port = int(raw)
    except ValueError as error:
        raise SystemExit(f"invalid QUANT_IPV6_PROXY_PORT: {raw}") from error
    if not 1 <= port <= 65535:
        raise SystemExit(f"invalid QUANT_IPV6_PROXY_PORT: {port}")
    return port


def configured_tcp_mss() -> int:
    raw = os.environ.get("QUANT_IPV6_TCP_MSS", "1220")
    try:
        mss = int(raw)
    except ValueError as error:
        raise SystemExit(f"invalid QUANT_IPV6_TCP_MSS: {raw}") from error
    if not 536 <= mss <= 1440:
        raise SystemExit(f"invalid QUANT_IPV6_TCP_MSS: {mss}")
    return mss


def clamp_accepted_ipv6_socket(conn: socket.socket, tcp_mss: int) -> None:
    """Clamp accepted IPv6 sockets to minimum MTU / safe MSS before TLS handshake to avoid PPPoE PMTUD blackholes."""
    if conn.family == socket.AF_INET6:
        try:
            conn.setsockopt(socket.IPPROTO_IPV6, getattr(socket, "IPV6_USE_MIN_MTU", 42), 1)
        except OSError:
            pass
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_MAXSEG, tcp_mss)
    except OSError:
        pass


def install_ipv6_mtu_clamp() -> None:
    """Hook asyncio's accepted-socket setup so TLS ServerHello/Certificate and large bodies never exceed PPPoE MTU."""
    global _MTU_CLAMP_INSTALLED
    if _MTU_CLAMP_INSTALLED:
        return
    tcp_mss = configured_tcp_mss()
    orig_accept2 = asyncio.selector_events.BaseSelectorEventLoop._accept_connection2

    async def clamped_accept2(self, protocol_factory, conn, extra, *args, **kwargs):
        clamp_accepted_ipv6_socket(conn, tcp_mss)
        return await orig_accept2(self, protocol_factory, conn, extra, *args, **kwargs)

    asyncio.selector_events.BaseSelectorEventLoop._accept_connection2 = clamped_accept2
    _MTU_CLAMP_INSTALLED = True


def main() -> None:
    install_ipv6_mtu_clamp()
    cert_file = CLOUDFLARE_CERT_FILE if "--origin-cert" in sys.argv or not CERT_FILE.exists() else CERT_FILE
    key_file = CLOUDFLARE_KEY_FILE if cert_file == CLOUDFLARE_CERT_FILE else KEY_FILE
    if not cert_file.exists() or not key_file.exists():
        raise SystemExit(f"missing TLS files: {cert_file}, {key_file}")
    port = configured_port()
    uvicorn.run(
        app,
        host="::",
        port=port,
        ssl_certfile=str(cert_file),
        ssl_keyfile=str(key_file),
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    if "--http" in sys.argv:
        install_ipv6_mtu_clamp()
        os.environ.setdefault("QUANT_IPV6_PROXY_PORT", "80")
        os.environ["QUANT_IPV6_PROXY_NO_TLS"] = "1"
        uvicorn.run(app, host="::", port=configured_port(), log_level="warning", access_log=False)
    else:
        main()
