"""py -3.12 -m quant_orchestrator.watch {serve|run|calibrate|report|grade|test-push}

    serve       打开网页驾驶舱（后台同时盯盘），浏览器访问 http://127.0.0.1:8765
    run         只盯盘不开网页（推送照常）
    calibrate   收盘后跑：更新分时库、重算阈值和历史胜率（serve/run 收盘后会自动跑）
    report      成功率统计
    grade       补对账：把之前进程没对完的已批准信号按纪律虚拟成交
    test-push   发一条测试推送
"""
from __future__ import annotations

import argparse
import threading
from datetime import datetime

from . import history, journal, notify, settings


def main() -> int:
    ap = argparse.ArgumentParser(description="AI 日内做T助手")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="网页驾驶舱 + 后台盯盘")
    s.add_argument("--lan", action="store_true", help="允许局域网访问（手机同一 WiFi）；没有登录保护")
    s.add_argument("--port", type=int)
    sub.add_parser("run", help="只盯盘，不开网页")
    sub.add_parser("shadow-report", help="实时AI主判影子小结（不调用AI）")
    c = sub.add_parser("calibrate", help="更新分时库 + 重算阈值和历史胜率")
    c.add_argument("--no-fetch", action="store_true", help="不抓新数据，只用本地库重算")
    r = sub.add_parser("report", help="成功率统计")
    r.add_argument("--since")
    g = sub.add_parser("grade", help="补对账之前没对完的已批准信号")
    g.add_argument("--before", help="只补这个日期之前的（YYYY-MM-DD）")
    sub.add_parser("test-push", help="发一条测试推送")
    args = ap.parse_args()

    cfg = settings.load()
    if args.cmd == "serve":
        from .server import serve
        serve(cfg, lan=args.lan, port=args.port)
        return 0
    if args.cmd == "run":
        from .engine import Engine
        print(f"盯盘：{'、'.join(p['stock_name'] for p in cfg['profiles'])}；推送："
              f"{'、'.join(notify.NAMES[k] for k in notify.targets(cfg)) or '未配置（只在终端打印）'}")
        Engine(cfg).run_forever(threading.Event())
        return 0
    if args.cmd == "shadow-report":
        from . import live_report
        print(live_report.text(journal.conn()))
        return 0
    if args.cmd == "calibrate":
        calib = history.calibrate(cfg, fetch=not args.no_fetch)
        print(history.describe(calib, cfg))
        return 0
    if args.cmd == "report":
        print(journal.report(journal.conn(), args.since))
        return 0
    if args.cmd == "grade":
        from .engine import Engine
        # 默认不碰今天：今天可能还有未了结的持仓，不能把它虚拟对账掉。
        print(Engine(cfg).grade_ungraded(args.before or datetime.now().strftime("%Y-%m-%d")))
        return 0
    if args.cmd == "test-push":
        if not notify.targets(cfg):
            print("还没配置推送通道：在网页驾驶舱的「推送中心」填，或在 quant_orchestrator/.env 里填 "
                  "QO_PUSH_FEISHU_WEBHOOK / QO_PUSH_WECOM_WEBHOOK / QO_PUSH_SERVERCHAN_KEY")
            return 1
        res = notify.send(cfg, notify.plain_message("AI 做T助手测试", "收到这条说明推送通了。"))
        print(res)
        return 0 if all(r["ok"] for r in res) else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
