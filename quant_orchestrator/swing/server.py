"""QUANT·SWING V2 独立 Web 工作台后端（FastAPI + SSE，默认端口 :8766）。

与现有 :8765 做T工作台彻底物理隔离，不共用任何数据库、配置文件或路由。
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import engine as engine_mod, market_data, notify_cards, scanner, settings

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(eng: engine_mod.SwingEngine | None = None, start_daemon: bool = True) -> FastAPI:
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
