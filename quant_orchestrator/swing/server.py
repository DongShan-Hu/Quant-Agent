"""QUANT·SWING V2 独立 Web 工作台后端（FastAPI + SSE，默认端口 :8766）。

与现有 :8765 做T工作台彻底物理隔离，不共用任何数据库、配置文件或路由。
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders

from ..watch import llm as watch_llm
from . import engine as engine_mod, market_data, notify_cards, scanner, settings

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _swing_login_html(bad_token: bool = False) -> str:
    err = '<p style="color:#ff5d6c;margin:0 0 12px;font-size:13px">口令错误，请重试</p>' if bad_token else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>QUANT·SWING — 远程访问验证</title></head>
<body style="background:#0b0e14;color:#e6edf3;font-family:-apple-system,BlinkMacSystemFont,'SF Pro Text',sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:16px;box-sizing:border-box">
<form method="post" action="/_auth/login" style="background:#141923;border:1px solid #263042;border-radius:14px;padding:24px;width:min(340px,100%);box-sizing:border-box;box-shadow:0 16px 40px rgba(0,0,0,.45)">
<h3 style="margin:0 0 8px;font-size:17px;letter-spacing:.3px">QUANT·SWING 远程访问验证</h3>
<p style="font-size:13px;color:#8b949e;margin:0 0 16px;line-height:1.5">本机 127.0.0.1 默认免密；远程访问请输入访问口令。</p>
{err}<input type="password" name="token" placeholder="输入访问口令" autofocus autocomplete="current-password" style="width:100%;box-sizing:border-box;padding:11px 12px;border-radius:8px;border:1px solid #303a4d;background:#0d1118;color:#fff;font-size:16px;margin-bottom:14px">
<button type="submit" style="width:100%;padding:11px;border:none;border-radius:8px;background:#2f81f7;color:#fff;cursor:pointer;font-weight:600;font-size:15px">进入波段工作台</button>
</form></body></html>"""


def _swing_cookie_header(token: str, *, secure: bool = False) -> str:
    cookie = SimpleCookie()
    cookie["swing_token"] = token
    cookie["swing_token"]["path"] = "/"
    cookie["swing_token"]["max-age"] = 30 * 86400
    cookie["swing_token"]["httponly"] = True
    cookie["swing_token"]["samesite"] = "lax"
    if secure:
        cookie["swing_token"]["secure"] = True
    return cookie["swing_token"].OutputString()


class _LanAuthMiddleware:
    """纯 ASGI 远程/公网口令鉴权中间件（不干扰 SSE /api/stream 流式推送）。"""

    def __init__(self, app, engine: engine_mod.SwingEngine, lan_token: str | None = None):
        self.app = app
        self.engine = engine
        self.lan_token = lan_token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        path = request.url.path
        expected = (self.lan_token if self.lan_token is not None else (
            os.getenv("SWING_LAN_TOKEN") or str(self.engine.cfg.get("lan_access_token") or "")
        )).strip()

        if not expected or path.startswith("/static/") or path == "/favicon.ico":
            if path.startswith("/static/") or path == "/favicon.ico":
                async def send_static(message):
                    if message["type"] == "http.response.start":
                        hdrs = MutableHeaders(scope=message)
                        if "cache-control" not in hdrs:
                            hdrs.append("cache-control", "public, max-age=86400")
                    await send(message)

                await self.app(scope, receive, send_static)
            else:
                await self.app(scope, receive, send)
            return

        client_host = request.client.host if request.client else ""
        is_proxied = any(
            request.headers.get(h)
            for h in ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "cf-connecting-ip")
        )
        is_https = request.headers.get("x-forwarded-proto", "").lower() == "https" or scope.get("scheme") == "https"

        # 仅本机直连回环（127.0.0.1 / ::1）默认免密；经外部反代或远端进入均校验口令
        if client_host in ("127.0.0.1", "::1") and not is_proxied:
            await self.app(scope, receive, send)
            return

        if path == "/_auth/login" and request.method == "POST":
            body_bytes = await request.body()
            form = parse_qs(body_bytes.decode("utf-8", errors="ignore"))
            submitted = str((form.get("token") or [""])[0]).strip()
            if submitted and hmac.compare_digest(submitted, expected):
                resp = RedirectResponse(url="/", status_code=303)
                resp.set_cookie(
                    "swing_token",
                    expected,
                    httponly=True,
                    samesite="lax",
                    secure=is_https,
                    max_age=30 * 86400,
                )
                await resp(scope, receive, send)
                return
            resp = HTMLResponse(_swing_login_html(bad_token=True), status_code=401)
            await resp(scope, receive, send)
            return

        auth_hdr = request.headers.get("authorization", "")
        bearer = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
        q_tok = request.query_params.get("token", "")
        supplied = (
            bearer
            or request.headers.get("x-swing-token")
            or q_tok
            or request.cookies.get("swing_token")
            or ""
        ).strip()
        if supplied and hmac.compare_digest(supplied, expected):
            if q_tok and request.method == "GET" and not path.startswith("/api/"):
                resp = RedirectResponse(url="/", status_code=302)
                resp.set_cookie(
                    "swing_token",
                    expected,
                    httponly=True,
                    samesite="lax",
                    secure=is_https,
                    max_age=30 * 86400,
                )
                await resp(scope, receive, send)
                return
            if not request.cookies.get("swing_token"):
                cookie_val = _swing_cookie_header(expected, secure=is_https)

                async def send_with_cookie(message):
                    if message["type"] == "http.response.start":
                        hdrs = MutableHeaders(scope=message)
                        hdrs.append("set-cookie", cookie_val)
                    await send(message)

                await self.app(scope, receive, send_with_cookie)
            else:
                await self.app(scope, receive, send)
            return

        if path.startswith("/api/"):
            resp = JSONResponse({"error": "未授权：请提供有效的访问口令"}, status_code=401)
        else:
            resp = HTMLResponse(_swing_login_html(bad_token=bool(supplied)), status_code=401)
        await resp(scope, receive, send)


def create_app(
    eng: engine_mod.SwingEngine | None = None,
    start_daemon: bool = True,
    lan_token: str | None = None,
) -> FastAPI:
    swing_eng = eng or engine_mod.SwingEngine()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_daemon:
            swing_eng.start()
        try:
            yield
        finally:
            if start_daemon:
                swing_eng.stop()

    app = FastAPI(title="QUANT·SWING V2 AI选股与波段操盘工作台", version="2.0.0", lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(_LanAuthMiddleware, engine=swing_eng, lan_token=lan_token)
    app.state.engine = swing_eng

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        idx_file = STATIC_DIR / "index.html"
        if not idx_file.exists():
            return JSONResponse({"status": "ok", "msg": "static/index.html not found"})
        return FileResponse(str(idx_file), headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    def health():
        return {"ok": True, "service": "quant-swing-v2", "port": swing_eng.cfg.get("server_port", 8766)}

    @app.get("/api/state")
    def get_state():
        return swing_eng.payload()

    @app.get("/api/stream")
    async def stream_state(request: Request):
        async def _gen():
            last_ver = -1
            while True:
                if await request.is_disconnected():
                    break
                cur_ver = swing_eng._state_version
                if cur_ver != last_ver:
                    last_ver = cur_ver
                    data = json.dumps(swing_eng.payload(), ensure_ascii=False)
                    yield f"data: {data}\n\n"
                else:
                    yield ": keepalive\n\n"
                await asyncio.sleep(2.5)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/scan")
    def trigger_scan(body: dict[str, Any] = Body(default={})):
        use_ai = bool(body.get("use_ai", True))
        send_push = bool(body.get("send_push", False))
        started = swing_eng.trigger_scan_async(use_ai=use_ai, send_push=send_push)
        return {"ok": True, "started": started, "scanning": swing_eng.scanning}

    @app.post("/api/watchlist/{code}/status")
    def set_watchlist_status(code: str, body: dict[str, Any] = Body(...)):
        status = str(body.get("status") or "").upper()
        if status not in ("ACTIVE", "IGNORED", "PINNED"):
            raise HTTPException(400, "无效状态，仅支持 ACTIVE / IGNORED / PINNED")
        wl_date, _ = swing_eng.store.get_watchlist()
        if not wl_date:
            raise HTTPException(404, "暂无观察池记录")
        swing_eng.store.update_watchlist_status(wl_date, code, status)
        swing_eng._bump()
        return {"ok": True, "code": settings.clean_code(code), "status": status}

    @app.post("/api/positions/open")
    def open_position(body: dict[str, Any] = Body(...)):
        try:
            pos = swing_eng.open_manual_position(body)
            return {"ok": True, "position": pos}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/positions/{pid}/close")
    def close_position(pid: int, body: dict[str, Any] = Body(...)):
        try:
            res = swing_eng.close_manual_position(pid, body)
            return {"ok": True, **res}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.patch("/api/positions/{pid}")
    def patch_position(pid: int, body: dict[str, Any] = Body(...)):
        pos = swing_eng.store.get_position(pid)
        if not pos:
            raise HTTPException(404, "持仓不存在")
        try:
            swing_eng.store.update_position_levels(pid, **body)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, f"非法参数: {exc}")
        swing_eng._bump()
        return {"ok": True, "position": swing_eng.store.get_position(pid)}

    @app.post("/api/signals/{sid}/dismiss")
    def dismiss_signal(sid: int):
        swing_eng.store.update_signal_state(sid, "DISMISSED")
        swing_eng._bump()
        return {"ok": True, "id": sid}

    @app.get("/api/backtest")
    def get_backtest():
        bt = swing_eng._load_backtest_cache()
        if bt is not None:
            swing_eng._backtest_cache = bt
        return {"ok": True, "backtesting": swing_eng.backtesting, "report": bt}

    @app.post("/api/backtest/run")
    def run_backtest_api():
        started = swing_eng.trigger_backtest_async()
        return {"ok": True, "started": started, "backtesting": swing_eng.backtesting}

    @app.get("/api/blindtest")
    def get_blindtest():
        return {"ok": True, "data": scanner.build_oos_blindtest_cases(limit=8)}

    @app.get("/api/settings")
    def get_settings():
        return {"ok": True, "config": settings.redacted_view(swing_eng.cfg)}

    @app.post("/api/settings")
    def post_settings(body: dict[str, Any] = Body(...)):
        updated = swing_eng.update_settings(body)
        return {"ok": True, "config": updated}

    @app.get("/api/llm/overview")
    async def get_llm_overview(base_url: str | None = None, api_key_env: str | None = None):
        """只读复用 watch.llm 探测本机 Magpie 可用厂商、模型列表与脱敏额度摘要。"""
        def _collect() -> dict[str, Any]:
            cfg = swing_eng.cfg
            t_base = str(base_url or cfg.get("ai_base_url") or watch_llm.MAGPIE_BASE_URL).strip().rstrip("/")
            t_env = str(api_key_env or cfg.get("ai_api_key_env") or "MAGPIE_API_KEY").strip()
            models_info = watch_llm.probe_models(t_base, t_env)
            magpie_base = t_base if watch_llm.preset_for_url(t_base) == "magpie" else watch_llm.MAGPIE_BASE_URL
            magpie = watch_llm.probe_magpie_telemetry(magpie_base, period="today", timeout=1.5)
            # 仅提炼前端下拉提示需要的各厂商脱敏余量，绝不泄露原始邮箱/密钥
            vendor_quotas: dict[str, dict[str, Any]] = {}
            for p in (magpie.get("vendors") or []):
                v = str(p.get("provider") or p.get("vendor") or "")
                if not v:
                    continue
                rem = p.get("remaining_pct")
                vendor_quotas[v] = {
                    "label": p.get("name") or p.get("label") or v,
                    "remaining_pct": rem,
                    "active_accounts": p.get("active_accounts", 0),
                    "total_accounts": p.get("total_accounts", 0),
                }
            return {
                "ok": bool(models_info.get("ok")),
                "error": models_info.get("error") or "",
                "base_url": models_info.get("base_url") or t_base,
                "api_key_env": models_info.get("api_key_env") or t_env,
                "vendors": models_info.get("vendors") or [],
                "models": models_info.get("models") or [],
                "magpie_online": bool(magpie.get("available")),
                "vendor_quotas": vendor_quotas,
                "current": {
                    "ai_enabled": bool(cfg.get("ai_enabled", True)),
                    "ai_base_url": str(cfg.get("ai_base_url") or ""),
                    "ai_api_key_env": str(cfg.get("ai_api_key_env") or ""),
                    "ai_scanner_model": str(cfg.get("ai_scanner_model") or ""),
                    "ai_intraday_model": str(cfg.get("ai_intraday_model") or ""),
                    "ai_fallback_model": str(cfg.get("ai_fallback_model") or ""),
                },
            }

        return await run_in_threadpool(_collect)

    @app.post("/api/llm/test")
    async def post_llm_test(body: dict[str, Any] = Body(...)):
        cfg = swing_eng.cfg
        base_url = str(body.get("base_url") or cfg.get("ai_base_url") or watch_llm.MAGPIE_BASE_URL).strip()
        api_key_env = str(body.get("api_key_env") or cfg.get("ai_api_key_env") or "MAGPIE_API_KEY").strip()
        model = str(body.get("model") or cfg.get("ai_scanner_model") or "").strip()
        if not model:
            raise HTTPException(400, "请先选择要测试的模型")
        return await run_in_threadpool(watch_llm.test_connection, base_url, api_key_env, model, 15.0)

    @app.post("/api/push/test")
    def test_push(body: dict[str, Any] = Body(default={})):
        only = body.get("only")
        res = notify_cards.send_test_card(swing_eng.cfg, swing_eng.store, only=only)
        swing_eng._bump()
        return {"ok": any(r.get("ok") for r in res), "results": res}

    @app.get("/api/chart/{symbol}")
    def get_chart(symbol: str, period: str = "day"):
        if period not in ("minute", "day", "week", "month"):
            raise HTTPException(400, "period 仅支持 minute / day / week / month")
        return market_data.fetch_chart_series(symbol, period=period)

    @app.get("/api/sparklines")
    def get_sparklines(codes: str = ""):
        syms = [c.strip() for c in codes.split(",") if c.strip()][:32]
        return {"ok": True, "series": market_data.fetch_sparklines(syms)}

    return app
