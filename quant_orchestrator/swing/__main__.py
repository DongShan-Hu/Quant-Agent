"""QUANT·SWING V2 独立 CLI 入口。

用法：
  py -3.12 -m quant_orchestrator.swing serve [--port 8766] [--host 127.0.0.1]
  py -3.12 -m quant_orchestrator.swing scan [--no-ai] [--push]
  py -3.12 -m quant_orchestrator.swing backtest
  py -3.12 -m quant_orchestrator.swing status
"""
from __future__ import annotations

import argparse
import json
import sys

from . import backtest, scanner, settings, storage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quant_orchestrator.swing", description="QUANT·SWING V2 AI选股与波段操盘工作台")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="启动独立 :8766 Web 工作台与实时监控守护进程")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument("--token", default=None, help="远程/反代访问口令（不传则读 SWING_LAN_TOKEN 或 swing.json）")

    p_scan = sub.add_parser("scan", help="立即执行一次全 A 主板盘前/盘后扫描与 AI 复核")
    p_scan.add_argument("--no-ai", action="store_true", help="仅跑量化初筛，不调用 AI 复核")
    p_scan.add_argument("--push", action="store_true", help="扫描完毕推送预案卡片")

    sub.add_parser("backtest", help="执行全 A 主板 IS/OOS 严格回测并更新报告缓存")
    sub.add_parser("status", help="查看当前观察池、持仓与周期状态摘要")

    args = parser.parse_args(argv)
    cfg = settings.load()

    if args.cmd == "serve":
        import uvicorn
        from .server import create_app

        port = int(args.port or cfg.get("server_port", 8766))
        app = create_app(start_daemon=True, lan_token=args.token)
        print(f"QUANT·SWING V2 工作台启动于 http://{args.host}:{port}/", flush=True)
        uvicorn.run(app, host=args.host, port=port, log_level="warning")
        return 0

    if args.cmd == "scan":
        res = scanner.run_daily_scan(cfg=cfg, use_ai=not args.no_ai, send_push=args.push)
        out = {
            "date": res["date"],
            "regime": {k: v for k, v in res["regime"].items() if k != "lu_codes_today"},
            "scanned_spots": res["scanned_spots"],
            "scanned_klines": res["scanned_klines"],
            "candidates_count": len(res["candidates"]),
            "ai_status": res["ai_status"],
            "elapsed_sec": res["elapsed_sec"],
            "top_candidates": [
                {
                    "code": x["code"], "name": x["name"], "sector": x["sector"],
                    "strategy": x["strategy"], "quant_score": x["quant_score"],
                    "ai_score": x.get("ai_score"), "ai_verdict": x.get("ai_verdict"),
                    "target_zone": x.get("target_zone"), "ai_reason": x.get("ai_reason"),
                }
                for x in res["candidates"][:10]
            ],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "backtest":
        rep = backtest.run_full_backtest(cfg=cfg, save_cache=True)
        print(json.dumps({
            "version": rep["version"],
            "universe_stocks": rep["universe_stocks"],
            "regime_distribution": rep["regime_distribution"],
            "IS_signal_limit": rep["IS"]["signal_level_limit"],
            "IS_portfolio_limit": {k: v for k, v in rep["IS"]["portfolio_limit"].items() if k != "equity_curve"},
            "OOS_signal_limit": rep["OOS"]["signal_level_limit"],
            "OOS_portfolio_limit": {k: v for k, v in rep["OOS"]["portfolio_limit"].items() if k != "equity_curve"},
        }, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "status":
        st = storage.SwingStore()
        wl_dt, wl = st.get_watchlist()
        print(json.dumps({
            "regime": st.latest_regime(),
            "watchlist_date": wl_dt,
            "watchlist_count": len(wl),
            "open_positions": st.list_positions("OPEN"),
            "journal": st.journal_summary(),
        }, ensure_ascii=False, indent=2))
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
