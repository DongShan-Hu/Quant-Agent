"""网页驾驶舱后端：FastAPI + SSE（每 3 秒推一次完整状态），盯盘引擎在后台线程里跑。

    py -3.12 -m quant_orchestrator.watch serve            # 打开 http://127.0.0.1:8765
    py -3.12 -m quant_orchestrator.watch serve --lan      # 允许同一局域网的手机访问（注意：没有登录保护）
"""
from __future__ import annotations

import asyncio
import json
import math
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import Body, FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import journal, notify, settings
from .engine import Engine

STATIC = Path(__file__).parent / "static"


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


def create_app(cfg: dict, engine: Engine | None = None, start_engine: bool = True) -> FastAPI:
    engine = engine or Engine(cfg)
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
    app.state.engine = engine
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def state() -> dict:
        return clean(engine.payload())

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    def get_state():
        return JSONResponse(state())

    @app.get("/api/stream")
    async def stream():
        async def gen():
            while True:
                data = await run_in_threadpool(state)
                yield f"data: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
                await asyncio.sleep(cfg["poll_sec"])
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/confirm")
    def confirm(body: dict = Body(...)):
        return {"result": engine.confirm(int(body["id"]), body.get("price") or None,
                                         int(body["shares"]) if body.get("shares") else None)}

    @app.post("/api/dismiss")
    def dismiss(body: dict = Body(...)):
        return {"result": engine.dismiss(int(body["id"]))}

    @app.post("/api/close")
    def close(body: dict = Body(...)):
        return {"result": engine.close_manual(int(body["id"]), body.get("price") or None)}

    @app.post("/api/ask")
    async def ask(body: dict = Body(...)):
        return {"result": await run_in_threadpool(engine.ask_now, str(body["code"]))}

    @app.post("/api/push/config")
    def push_config(body: dict = Body(...)):
        keys = ("feishu_webhook", "wecom_webhook", "serverchan_key",
                "email_user", "email_auth_code", "email_to", "email_smtp_host", "email_smtp_port")
        settings.save_push(cfg, {k: str(body.get(k, "")).strip() for k in keys if k in body})
        return {"result": "ok", "channels": [notify.NAMES[k] for k in notify.targets(cfg)]}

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
    def report():
        return {"text": journal.report(engine.db)}

    return app


def serve(cfg: dict, lan: bool = False, port: int | None = None) -> None:
    import uvicorn

    host = "0.0.0.0" if lan else "127.0.0.1"
    port = port or cfg["server_port"]
    print(f"AI 做T驾驶舱：http://127.0.0.1:{port}" + ("（局域网可访问，无登录保护）" if lan else ""), flush=True)
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="warning")
