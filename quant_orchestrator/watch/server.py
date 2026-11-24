"""网页驾驶舱后端：FastAPI + SSE（每 3 秒推一次完整状态），盯盘引擎在后台线程里跑。

    py -3.12 -m quant_orchestrator.watch serve            # 打开 http://127.0.0.1:8765
    py -3.12 -m quant_orchestrator.watch serve --lan      # 局域网访问（配合 --token 启用口令保护，本机 127.0.0.1 免密）
"""
from __future__ import annotations

import asyncio
import hmac
import json
import math
import mimetypes
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from http.cookies import SimpleCookie
from pathlib import Path

from fastapi import Body, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware

from . import day_replay, journal, live_journal, live_report, llm, notify, settings
from .engine import Engine
from ..log import get_logger

logger = get_logger(__name__)

STATIC = Path(__file__).parent / "static"

# Windows 注册表可能把 .js 识别成 text/plain，显式固定为脚本 MIME，
# 避免 StaticFiles 在部分机器上返回错误 Content-Type。
mimetypes.add_type("text/javascript", ".js")


def clean(x):
    """NaN/inf → None、numpy 标量 → Python（浏览器的 JSON.parse 不认 NaN）。"""
    if isinstance(x, datetime):
        return x.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if hasattr(x, "item") and not isinstance(x, (str, bytes)):
        try:
            x = x.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    return x


def _lan_login_html(bad_token: bool = False) -> str:
    err = '<p style="color:#ff6b6b;margin:8px 0">口令错误，请重试</p>' if bad_token else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>AI 做T驾驶舱 - 局域网验证</title></head>
<body style="background:#0f1419;color:#e6edf3;font-family:sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:16px;box-sizing:border-box">
<form method="get" action="/" style="background:#161b22;border:1px solid #30363d;border-radius:10px;padding:22px;width:min(320px,100%);box-sizing:border-box">
<h3 style="margin:0 0 12px">局域网访问口令</h3>
<p style="font-size:13px;color:#8b949e;margin:0 0 12px">本机 127.0.0.1 默认免密；局域网设备请输入启动口令。</p>
{err}<input type="password" name="token" placeholder="输入访问口令" autofocus style="width:100%;box-sizing:border-box;padding:10px;border-radius:6px;border:1px solid #30363d;background:#0d1117;color:#fff;font-size:16px;margin-bottom:12px">
<button type="submit" style="width:100%;padding:10px;border:none;border-radius:6px;background:#2f81f7;color:#fff;cursor:pointer;font-weight:600">进入驾驶舱</button>
</form></body></html>"""


def _watch_cookie_header(token: str) -> str:
    cookie = SimpleCookie()
    cookie["watch_token"] = token
    cookie["watch_token"]["path"] = "/"
    cookie["watch_token"]["max-age"] = 30 * 86400
    cookie["watch_token"]["httponly"] = True
    cookie["watch_token"]["samesite"] = "lax"
    return cookie["watch_token"].OutputString()


class _LanAuthMiddleware:
    """纯 ASGI 局域网/公网口令鉴权与静态资源缓存头中间件。

    不使用 Starlette BaseHTTPMiddleware，避免 SSE (/api/stream) 断连时抛出
    RuntimeError("No response returned.") 或干扰流式分片推送。
    """

    def __init__(self, app, engine: Engine, lan_token: str | None = None):
        self.app = app
        self.engine = engine
        self.lan_token = lan_token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        path = request.url.path
        expected = (self.lan_token if self.lan_token is not None else (
            os.getenv("WATCH_LAN_TOKEN") or str(self.engine.cfg.get("lan_access_token") or "")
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
        # 仅本机直连回环（127.0.0.1 / ::1）默认免密便捷访问，经外部反代或远端进入均校验口令（D-008）
        if client_host in ("127.0.0.1", "::1") and not is_proxied:
            await self.app(scope, receive, send)
            return

        auth_hdr = request.headers.get("authorization", "")
        bearer = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
        q_tok = request.query_params.get("token", "")
        supplied = (bearer or request.headers.get("x-watch-token") or q_tok or request.cookies.get("watch_token") or "").strip()
        if supplied and hmac.compare_digest(supplied, expected):
            if q_tok and request.method == "GET" and not path.startswith("/api/"):
                resp = RedirectResponse(url="/", status_code=302)
                resp.set_cookie("watch_token", expected, httponly=True, samesite="lax", max_age=30 * 86400)
                await resp(scope, receive, send)
                return
            if not request.cookies.get("watch_token"):
                cookie_val = _watch_cookie_header(expected)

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
            resp = JSONResponse({"error": "未授权：请提供有效的局域网访问口令"}, status_code=401)
        else:
            resp = HTMLResponse(_lan_login_html(bad_token=bool(supplied)), status_code=401)
        await resp(scope, receive, send)


def create_app(cfg: dict, engine: Engine | None = None, start_engine: bool = True,
               watch_config: bool = False, lan_token: str | None = None,
               config_path: Path | None = None) -> FastAPI:
    engine = engine or Engine(cfg, allow_preview_minutes=start_engine)
    if watch_config:
        engine.enable_config_watch(config_path)
    save_path = config_path or engine._watch_config_path or settings.CONFIG_PATH
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_engine:
            threading.Thread(target=engine.run_forever, args=(stop,), daemon=True).start()
        yield
        stop.set()
        if not start_engine:
            engine.close()

    app = FastAPI(title="AI 做T驾驶舱", lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=6)
    app.add_middleware(_LanAuthMiddleware, engine=engine, lan_token=lan_token)
    app.state.engine = engine
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def state() -> dict:
        return clean(engine.payload())

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(STATIC / "favicon.ico")

    @app.get("/api/state")
    def get_state():
        return JSONResponse(state())

    @app.get("/api/stream")
    async def stream(skip_initial: int = 0, mode: str = "full"):
        notify_only = str(mode or "").lower() == "notify"

        async def gen():
            last_payload = None
            first = True
            last_emit = time.monotonic()
            try:
                while True:
                    try:
                        data = await run_in_threadpool(state)
                    except Exception as exc:
                        logger.warning("SSE 读取状态跳过一轮: %s", exc)
                        await asyncio.sleep(float(engine.cfg.get("poll_sec") or cfg["poll_sec"]))
                        continue
                    payload = json.dumps(data, ensure_ascii=False, default=str, sort_keys=True, separators=(",", ":"))
                    if first and skip_initial:
                        first = False
                        last_payload = payload
                        last_emit = time.monotonic()
                        ready = json.dumps(
                            {"type": "ready", "updated": data.get("updated") or ""},
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        yield f"data: {ready}\n\n"
                    elif payload != last_payload:
                        first = False
                        last_payload = payload
                        last_emit = time.monotonic()
                        if notify_only:
                            tick = json.dumps(
                                {"type": "tick", "updated": data.get("updated") or ""},
                                ensure_ascii=False,
                                separators=(",", ":"),
                            )
                            yield f"data: {tick}\n\n"
                        else:
                            yield f"data: {payload}\n\n"
                    elif time.monotonic() - last_emit >= 15.0:
                        last_emit = time.monotonic()
                        yield ": keepalive\n\n"
                    await asyncio.sleep(float(engine.cfg.get("poll_sec") or cfg["poll_sec"]))
            except asyncio.CancelledError:
                return

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    def _parse_shares(body: dict) -> tuple[int | None, str | None]:
        """兼容手数 lots（1手=100股）与旧字段 shares。"""
        raw_lots = body.get("lots")
        if raw_lots not in (None, ""):
            try:
                f = float(raw_lots)
            except (TypeError, ValueError):
                return None, "手数必须是正整数"
            if f <= 0 or abs(f - round(f)) > 1e-6:
                return None, "手数必须是正整数"
            return int(round(f)) * 100, None
        raw_sh = body.get("shares")
        if raw_sh not in (None, ""):
            try:
                return int(raw_sh), None
            except (TypeError, ValueError):
                return None, "股数必须是 100 的正整数倍"
        return None, None

    @app.post("/api/confirm")
    def confirm(body: dict = Body(...)):
        shares, err = _parse_shares(body)
        if err:
            return JSONResponse({"result": err, "error": err}, status_code=400)
        return {"result": engine.confirm(int(body["id"]), body.get("price") or None,
                                         shares,
                                         hang_price=float(body["hang_price"]) if body.get("hang_price") else None)}

    @app.post("/api/dismiss")
    def dismiss(body: dict = Body(...)):
        return {"result": engine.dismiss(int(body["id"]))}

    @app.post("/api/close")
    def close(body: dict = Body(...)):
        return {"result": engine.close_manual(int(body["id"]), body.get("price") or None)}

    @app.post("/api/signal/follow")
    def follow_signal(body: dict = Body(...)):
        shares, err = _parse_shares(body)
        if err or not shares:
            return JSONResponse({"result": err or "请填写有效的成交手数", "error": err or "请填写有效的成交手数"}, status_code=400)
        try:
            sid = int(body["id"])
            price = float(body["price"])
            hp = float(body["hang_price"]) if body.get("hang_price") else None
            sp = float(body["stop_price"]) if body.get("stop_price") else None
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "请填写完整的指令编号、实际成交价与手数"}, status_code=400)
        res = engine.follow_signal(sid, price, shares, hang_price=hp, stop_price=sp)
        if res != "ok":
            return JSONResponse({"result": res, "error": res}, status_code=400)
        return {"result": "ok", "id": sid}

    @app.post("/api/signal/stop_ref")
    def stop_ref_track(body: dict = Body(...)):
        try:
            sid = int(body["id"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "请提供有效的信号编号 id"}, status_code=400)
        res = engine.stop_ref_track(sid)
        if res != "ok":
            return JSONResponse({"result": res, "error": res}, status_code=400)
        return {"result": "ok"}

    @app.post("/api/signal/close_price")
    def update_signal_close_price(body: dict = Body(...)):
        try:
            sid = int(body["id"])
            px = float(body["price"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "请提供有效的信号编号 id 与平仓价 price"}, status_code=400)
        res = engine.update_close_price(sid, px)
        if res != "ok":
            return JSONResponse({"result": res, "error": res}, status_code=400)
        return {"result": "ok"}

    @app.post("/api/position/open")
    def open_manual_position(body: dict = Body(...)):
        shares, err = _parse_shares(body)
        if err or not shares:
            return JSONResponse({"result": err or "请填写有效的成交手数（1手=100股）", "error": err or "请填写有效的成交手数（1手=100股）"}, status_code=400)
        try:
            code = str(body["code"]).strip()
            side = str(body["side"]).strip().upper()
            price = float(body["price"])
            hp = float(body["hang_price"]) if body.get("hang_price") else None
            sp = float(body["stop_price"]) if body.get("stop_price") else None
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "请填写完整的标的、方向、成交价与手数"}, status_code=400)
        res, sid = engine.open_manual(code, side, price, shares, hang_price=hp, stop_price=sp)
        if res != "ok":
            return JSONResponse({"result": res, "error": res}, status_code=400)
        return {"result": "ok", "id": sid}

    @app.post("/api/position/resume")
    def resume_position(body: dict = Body(...)):
        try:
            sid = int(body["id"])
            ns = float(body["new_stop"]) if body.get("new_stop") else None
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "请提供有效的信号编号 id"}, status_code=400)
        res = engine.resume_position(sid, new_stop=ns)
        if res != "ok":
            return JSONResponse({"result": res, "error": res}, status_code=400)
        return {"result": "ok"}

    @app.post("/api/position/reopen")
    def reopen_position(body: dict = Body(...)):
        try:
            sid = int(body["id"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "请提供有效的信号编号 id"}, status_code=400)
        res = engine.reopen_position(sid)
        if res != "ok":
            return JSONResponse({"result": res, "error": res}, status_code=400)
        return {"result": "ok"}

    @app.post("/api/position/hang")
    def update_position_hang(body: dict = Body(...)):
        try:
            sid = int(body["id"])
            hp = float(body["hang_price"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "请提供有效的信号编号 id 与挂单价 hang_price"}, status_code=400)
        res = engine.update_hang_price(sid, hp)
        if res != "ok":
            return JSONResponse({"result": res, "error": res}, status_code=400)
        return {"result": "ok"}

    @app.post("/api/position/mode")
    def set_position_mode(body: dict = Body(...)):
        try:
            sid = int(body["id"])
            mode = str(body.get("mode") or "").strip().lower()
            hp = float(body["hang_price"]) if body.get("hang_price") else None
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "请提供有效的信号编号 id 与模式 mode"}, status_code=400)
        res = engine.set_position_mode(sid, mode, hang_price=hp)
        if res != "ok":
            return JSONResponse({"result": res, "error": res}, status_code=400)
        return {"result": "ok"}

    @app.post("/api/position/review")
    async def review_position(body: dict = Body(...)):
        try:
            sid = int(body["id"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "请提供有效的信号编号 id"}, status_code=400)
        out = await run_in_threadpool(engine.review_position, sid)
        if out.get("error"):
            return JSONResponse(clean(out), status_code=400)
        return clean(out)

    @app.post("/api/ask")
    async def ask(body: dict = Body(...)):
        return {"result": await run_in_threadpool(engine.ask_now, str(body["code"]))}

    @app.post("/api/live/reset_breaker")
    def reset_live_breaker():
        engine.live_shadow.reset_breaker()
        return {"result": "ok", "breaker": engine.live_shadow.breaker_status()}

    @app.post("/api/push/config")
    def push_config(body: dict = Body(...)):
        keys = ("feishu_webhook", "wecom_webhook", "serverchan_key",
                "email_user", "email_auth_code", "email_to", "email_smtp_host", "email_smtp_port")
        settings.save_push(engine.cfg, {k: str(body.get(k, "")).strip() for k in keys if k in body}, path=save_path)
        return {"result": "ok", "channels": [notify.NAMES[k] for k in notify.targets(engine.cfg)]}

    @app.get("/api/llm/overview")
    async def llm_overview(base_url: str | None = None, api_key_env: str | None = None,
                           period: str = "today", fallback_base_url: str | None = None,
                           fallback_api_key_env: str | None = None):
        """读取模型厂商/模型列表、本机 Magpie 额度与 Token 看板、环境密钥配置状态及驾驶舱自身消耗。"""
        def _collect() -> dict:
            cur_ai = llm.public_ai_state(engine.cfg)
            t_base = (base_url or cur_ai["ai_base_url"]).strip().rstrip("/")
            t_env = (api_key_env or cur_ai["ai_api_key_env"]).strip()
            models_info = llm.probe_models(t_base, t_env)

            fb_base = (fallback_base_url if fallback_base_url is not None else cur_ai["ai_fallback_base_url"]).strip().rstrip("/")
            fb_env = (fallback_api_key_env if fallback_api_key_env is not None else cur_ai["ai_fallback_api_key_env"]).strip()
            if fb_base and fb_base != t_base:
                fb_models = llm.probe_models(fb_base, fb_env or t_env)
            else:
                fb_models = None

            magpie_base = t_base if llm.preset_for_url(t_base) == "magpie" else llm.MAGPIE_BASE_URL
            magpie = llm.probe_magpie_telemetry(magpie_base, period=period, timeout=1.2)
            ref_date = engine.date or datetime.now().strftime("%Y-%m-%d")
            cockpit_tokens = live_journal.token_dashboard(engine.db, ref_date, days=7)
            env_keys = llm.detect_env_keys([
                cur_ai["ai_api_key_env"], cur_ai["ai_fallback_api_key_env"], t_env, fb_env,
            ])
            return clean({
                "presets": llm.PROVIDER_PRESETS,
                "ai_cfg": cur_ai,
                "ai_health": {
                    "available": engine.ai_available,
                    "last_error": engine.last_ai_error,
                    "last_ms": engine.last_ai_ms,
                    "calls": engine.ai_calls,
                    "max_calls": int(engine.cfg.get("max_ai_calls_per_day", 20)),
                },
                "breaker": engine.live_shadow.breaker_status(engine._clock_override or datetime.now()),
                "env_keys": env_keys,
                "probe": models_info,
                "fallback_probe": fb_models,
                "magpie": magpie,
                "cockpit_tokens": cockpit_tokens,
            })

        return JSONResponse(await run_in_threadpool(_collect))

    @app.post("/api/llm/test")
    async def llm_test(body: dict = Body(...)):
        base_url = str(body.get("base_url") or engine.cfg.get("ai_base_url") or "")
        api_key_env = str(body.get("api_key_env") or engine.cfg.get("ai_api_key_env") or "")
        model = str(body.get("model") or engine.cfg.get("live_ai_model") or engine.cfg.get("model") or "")
        res = await run_in_threadpool(llm.test_connection, base_url, api_key_env, model, 15.0)
        return clean(res)

    @app.post("/api/settings/ai")
    def save_ai_settings(body: dict = Body(...)):
        try:
            reset_breaker = bool(body.get("reset_breaker", True))
            out = engine.apply_ai_settings(body, reset_breaker=reset_breaker, save_path=save_path)
            return clean({"result": "ok", **out})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/settings/ai/restore_primary")
    def restore_primary_ai():
        last = engine.cfg.get("ai_failover_last")
        if not isinstance(last, dict) or not (last.get("from_model") or last.get("from_live_model")):
            return JSONResponse({"error": "当前没有可切回的历史主模型记录"}, status_code=400)
        updates = {
            "ai_base_url": last.get("from_base_url") or engine.cfg.get("ai_base_url"),
            "ai_api_key_env": last.get("from_api_key_env") or engine.cfg.get("ai_api_key_env"),
            "model": last.get("from_model") or engine.cfg.get("model"),
            "live_ai_model": last.get("from_live_model") or last.get("from_model") or engine.cfg.get("live_ai_model"),
            "ai_failover_last": None,
        }
        out = engine.apply_ai_settings(updates, reset_breaker=True, save_path=save_path)
        return clean({"result": "ok", **out})

    @app.post("/api/settings/ai/notify_retry")
    def retry_ai_notify():
        """手动重发自动切备告警；自动重试失败后作为兜底入口。"""
        try:
            out = engine.retry_failover_notice()
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return clean({"result": "ok", **out})

    @app.post("/api/digest/resend")
    def resend_daily_digest(body: dict | None = Body(default=None)):
        """手动重发某天日小结；自动化路径永远只能成功发送一次。"""
        date = str((body or {}).get("date") or "").strip() or None
        try:
            out = engine.resend_daily_digest(date)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return clean({"result": "ok", **out})

    @app.post("/api/push/test")
    def push_test(body: dict = Body(...)):
        """用当前选中票的真实盘面拼一张做T卡片发出去，检查样式和延迟。"""
        code = str(body.get("code") or cfg["profiles"][0]["stock_code"])
        only = body.get("channel") or None
        p = engine.payload()
        s = next((x for x in p["stocks"] if x["code"] == code), p["stocks"][0])
        price = float(s["quote"].get("最新价") or 0) or 10.0
        th = s["thresholds"]
        msg = notify.signal_message({
            "name": s["name"] + "（测试卡片）", "code": s["code"], "side": "BUY_T", "op": "测试",
            "price": price, "target": price * (1 + th["target_profit_rate"]),
            "stop": price * (1 - th["hard_stop_loss"]), "dev": s["row"].get("dev") or 0.0,
            "spread": (s["row"].get("l_chg") or 0.0) - (s["row"].get("chg") or 0.0),
            "win_rate": None, "hist_n": 0, "score": 0, "reason": "这是一张测试卡片，不是交易信号",
            "valid_until": datetime.now().strftime("%H:%M")})
        if only and only not in notify.targets(cfg):
            return {"result": f"{notify.NAMES.get(only, only)} 还没配置"}
        # 测试推送必须同步拿到真实结果；不能走 tick 的 outbox，否则会误报“没有配置”。
        res = engine._deliver(datetime.now(), msg, only)
        return {"result": res or "没有配置任何推送通道"}

    @app.get("/api/report")
    def report(since: str | None = None):
        since = (since or "").strip() or None
        if since:
            try:
                datetime.strptime(since, "%Y-%m-%d")
            except ValueError:
                return JSONResponse({"error": "since 必须是 YYYY-MM-DD"}, status_code=400)
        data = journal.report_data(engine.db, since=since)
        digest_date = engine.date or datetime.now().strftime("%Y-%m-%d")
        digest = journal.daily_digest(engine.db, digest_date)
        if digest:
            digest = {k: v for k, v in digest.items() if k != "text"}
        return clean({"text": journal.report(engine.db, data=data), "data": data,
                      "digest": digest, "digest_date": digest_date})

    @app.get("/api/ai/history")
    async def ai_history(date: str | None = None, code: str | None = None, mode: str = "auto",
                         limit: int = 120, include_report: int = 1):
        """按日期和标的分页回溯正式规则 AI 审核与实时影子 AI 判断记录。"""
        def _query() -> dict:
            n = max(1, min(int(limit), 300))
            dates = journal.ai_history_dates(engine.db)
            sel_date = (date or "").strip() or (dates[0] if dates else (engine.date or datetime.now().strftime("%Y-%m-%d")))
            stock_code = (code or "").strip() or None
            counts = live_journal.action_counts(engine.db, sel_date, stock_code)
            by_code = live_journal.counts_by_code(engine.db, sel_date)
            if mode == "candidate":
                resolved, actions = "candidate", ["CANDIDATE"]
            elif mode == "all":
                resolved, actions = "all", None
            elif mode == "key":
                resolved, actions = "key", ["CANDIDATE", "WATCH"]
            else:
                if counts.get("key_actions", 0) > 0:
                    resolved, actions = "key", ["CANDIDATE", "WATCH"]
                else:
                    resolved, actions = "all", None
            shadow = live_journal.judgements_filtered(engine.db, sel_date, stock_code, actions=actions, limit=n)
            formal = journal.signals_history(engine.db, sel_date, stock_code, limit=n)
            shadow_rep = live_report.text(engine.db, date=sel_date, cfg=cfg) if include_report else ""
            return clean({
                "dates": dates,
                "selected_date": sel_date,
                "code": stock_code or "",
                "resolved_mode": resolved,
                "counts": counts,
                "by_code": by_code,
                "formal": formal,
                "shadow": shadow,
                "shadow_report": shadow_rep,
                "profiles": [{"code": p["stock_code"], "name": p["stock_name"]} for p in cfg.get("profiles", [])],
            })

        return JSONResponse(await run_in_threadpool(_query))

    @app.get("/api/replay/days")
    async def replay_days():
        """列出可供工作台整日只读回看的历史交易日列表及摘要计数。"""
        def _query() -> dict:
            with engine.lock:
                cfg_copy = dict(engine.cfg)
                live_date = engine.date or datetime.now().strftime("%Y-%m-%d")
            days = day_replay.available_days(cfg_copy, engine.db, live_date=live_date)
            return clean({"live_date": live_date, "days": days})

        return JSONResponse(await run_in_threadpool(_query))

    @app.get("/api/replay/day")
    async def replay_day(date: str = ""):
        """按日期只读重建指定历史交易日全量工作台数据，不修改实时引擎状态。"""
        def _query() -> dict:
            with engine.lock:
                cfg_copy = dict(engine.cfg)
            return day_replay.build_day_payload(cfg_copy, engine.db, date)

        try:
            data = await run_in_threadpool(_query)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(clean(data))

    return app


def serve(cfg: dict, lan: bool = False, port: int | None = None, lan_token: str | None = None) -> None:
    import uvicorn

    host = "0.0.0.0" if lan else "127.0.0.1"
    port = port or cfg["server_port"]
    effective_token = (lan_token if lan_token is not None else (
        os.getenv("WATCH_LAN_TOKEN") or str(cfg.get("lan_access_token") or "")
    )).strip()
    if lan:
        note = ("（局域网访问已启用口令保护，本机 127.0.0.1 免密）" if effective_token
                else "（局域网开放访问且未设口令，建议加 --token 保护；本机 127.0.0.1 默认免密）")
    else:
        note = ""
    print(f"AI 做T驾驶舱：http://127.0.0.1:{port}{note}", flush=True)
    uvicorn.run(create_app(cfg, watch_config=True, lan_token=lan_token), host=host, port=port, log_level="warning")
