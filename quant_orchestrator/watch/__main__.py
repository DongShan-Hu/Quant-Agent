"""py -3.12 -m quant_orchestrator.watch {serve|run|calibrate|report|regrade|grade|test-push|export-bundle|import-bundle}

    serve          打开网页驾驶舱（后台同时盯盘），浏览器访问 http://127.0.0.1:8765
    run            只盯盘不开网页（推送照常）
    calibrate      收盘后跑：更新分时库、重算阈值和历史胜率（serve/run 收盘后会自动跑）
    report         成功率统计
    regrade        只读复算历史信号，另存新旧对照表
    grade          补对账：把之前进程没对完的已批准信号按纪律虚拟成交
    test-push      发一条测试推送
    export-bundle  导出加密的工作台配置与一致热备份数据包（用于跨机迁移）
    import-bundle  从加密迁移包恢复工作台配置与本地数据
"""
from __future__ import annotations

import argparse
import getpass
import os
import threading
from datetime import datetime
from pathlib import Path

from . import history, journal, notify, settings


def _resolve_bundle_passphrase(cli_pass: str | None) -> str:
    return cli_pass or os.environ.get("WATCH_BUNDLE_PASSPHRASE") or getpass.getpass("迁移包口令: ")


def main() -> int:
    ap = argparse.ArgumentParser(description="AI 日内做T助手")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="网页驾驶舱 + 后台盯盘")
    s.add_argument("--lan", action="store_true", help="允许局域网访问（建议配合 --token 设置访问口令；本机 127.0.0.1 默认免密）")
    s.add_argument("--port", type=int)
    s.add_argument("--token", help="局域网访问口令（也可用环境变量 WATCH_LAN_TOKEN 或配置 lan_access_token）")
    sub.add_parser("run", help="只盯盘，不开网页")
    sub.add_parser("shadow-report", help="实时AI主判影子小结（不调用AI）")
    c = sub.add_parser("calibrate", help="更新分时库 + 重算阈值和历史胜率")
    c.add_argument("--no-fetch", action="store_true", help="不抓新数据，只用本地库重算")
    r = sub.add_parser("report", help="成功率统计")
    r.add_argument("--since")
    rg = sub.add_parser("regrade", help="只读复算系统信号并导出新旧对照")
    rg.add_argument("--out", type=Path, required=True, help="新的 CSV 文件路径")
    rg.add_argument("--for-report", action="store_true", help="另存本机报表复算结果，保留原账")
    g = sub.add_parser("grade", help="补对账之前没对完的已批准信号")
    g.add_argument("--before", help="只补这个日期之前的（YYYY-MM-DD）")
    sub.add_parser("test-push", help="发一条测试推送")
    eb = sub.add_parser("export-bundle", help="导出加密工作台设置与运行数据库快照")
    eb.add_argument("--out", required=True, help="输出路径（如 watch-state.qowatch）")
    eb.add_argument("--passphrase", help="加密口令（也可通过环境变量 WATCH_BUNDLE_PASSPHRASE 或交互输入）")
    eb.add_argument("--include-paper", action="store_true", help="同时包含已封存模拟盘 data/paper_trading.db")
    ib = sub.add_parser("import-bundle", help="从加密迁移包恢复设置与运行数据库")
    ib.add_argument("bundle", help="迁移包文件路径")
    ib.add_argument("--passphrase", help="解密口令（也可通过环境变量 WATCH_BUNDLE_PASSPHRASE 或交互输入）")
    ib.add_argument("--no-overwrite", action="store_true", help="已存在的文件跳过不覆盖")
    args = ap.parse_args()

    if args.cmd == "export-bundle":
        from . import bundle
        info = bundle.export_bundle(
            Path(args.out), _resolve_bundle_passphrase(args.passphrase), include_paper=args.include_paper
        )
        mb = info["bundle_bytes"] / (1024 * 1024)
        print(f"已导出加密迁移包：{info['out_path']}（{info['file_count']} 个文件，{mb:.2f} MB）")
        return 0
    if args.cmd == "import-bundle":
        from . import bundle
        info = bundle.import_bundle(
            Path(args.bundle), _resolve_bundle_passphrase(args.passphrase), force=not args.no_overwrite
        )
        print(f"迁移包恢复完成：写入 {len(info['restored'])} 个，跳过 {len(info['skipped'])} 个")
        return 0

    cfg = settings.load()
    if args.cmd == "regrade":
        from . import regrade
        regrade.export(cfg, args.out, for_report=args.for_report)
        return 0
    if args.cmd in ("serve", "run"):
        try:
            days = history.refresh_trade_calendar()
            if days:
                print(f"A股交易日历缓存就绪（{days[0]} ~ {days[-1]}，共 {len(days)} 个交易日）", flush=True)
        except Exception as exc:
            print(f"更新 A 股交易日历失败，将结合行情时间戳判断开市：{exc}", flush=True)
        try:
            done = history.ensure_calibrated(cfg, fetch=True)
            if done:
                print(f"已自动离线补齐分时并校准：{', '.join(done)}", flush=True)
        except Exception as exc:
            print(f"启动离线分时校准失败，先用已有/默认阈值运行：{exc}", flush=True)
    if args.cmd == "serve":
        from .server import serve
        serve(cfg, lan=args.lan, port=args.port, lan_token=args.token)
        return 0
    if args.cmd == "run":
        from .engine import Engine
        print(f"盯盘：{'、'.join(p['stock_name'] for p in cfg['profiles'])}；推送："
              f"{'、'.join(notify.NAMES[k] for k in notify.targets(cfg)) or '未配置（只在终端打印）'}")
        eng = Engine(cfg)
        eng.enable_config_watch()
        eng.run_forever(threading.Event())
        return 0
    if args.cmd == "shadow-report":
        from . import live_report
        print(live_report.text(journal.conn()))
        return 0
    if args.cmd == "calibrate":
        if journal.DB_PATH.exists():
            with journal.readonly() as db:
                calib = history.calibrate(cfg, fetch=not args.no_fetch,
                                          snapshot_loader=lambda c, d: journal.overnight_snapshots(db, c, d))
        else:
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
