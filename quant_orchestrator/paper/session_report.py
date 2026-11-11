"""当日模拟盘小结 —— 收盘（或盘中任意时刻）跑一下就有。

回答四个问题：
  1. 今天赚了还是亏了，跑赢基准没有
  2. 做了几笔T，每笔的实现/浮动盈亏是多少
  3. 未平的腿现在什么状态、按现价平掉是什么结果
  4. 每只票的做T经济性 —— 哪些票根本不该做（最低佣金吃穿）

用法:
    py -3.12 -m quant_orchestrator.paper.session_report
    py -3.12 -m quant_orchestrator.paper.session_report --date 2026-08-11
"""

from __future__ import annotations

import argparse
import urllib.request
from datetime import datetime

from ..adapters.tencent_spot import get_tencent_spots, intraday_vwap
from . import fees, store
from .account import PaperAccount


def _sh_index() -> float | None:
    """上证综指最新点位（基准用，走和个股同一个腾讯接口）。"""
    try:
        raw = urllib.request.urlopen("https://qt.gtimg.cn/q=sh000001", timeout=8)
        return float(raw.read().decode("gbk", "ignore").split('"')[1].split("~")[3])
    except Exception:
        return None


def leg_float_pnl(leg: dict, price: float) -> tuple[float, float]:
    """未平腿按现价平掉的 (毛价差, 净盈亏)。"""
    sh = leg["shares"]
    if leg["direction"] == "positive":          # 先卖后买 -> 平仓是买
        close_px = price * (1 + fees.SLIPPAGE)
        close_cost = fees.buy_cost(close_px * sh)
        gross = (leg["open_price"] - close_px) * sh
    else:                                        # 先买后卖 -> 平仓是卖
        close_px = price * (1 - fees.SLIPPAGE)
        close_cost = fees.sell_cost(close_px * sh)
        gross = (close_px - leg["open_price"]) * sh
    return gross, gross - (leg["open_cost"] or 0.0) - close_cost


def main() -> int:
    ap = argparse.ArgumentParser(description="当日模拟盘小结")
    ap.add_argument("--date", default=None, help="默认今天")
    args = ap.parse_args()
    date = args.date or datetime.now().strftime("%Y-%m-%d")

    acct = PaperAccount()
    pos = acct.positions
    spots = get_tencent_spots(list(pos)) if pos else {}
    pv = sum(p["shares"] * ((spots.get(s) or {}).get("最新价") or p["avg_cost"])
             for s, p in pos.items())
    equity = pv + acct.cash
    init = acct.initial_capital

    print(f"\n{'=' * 66}")
    print(f"模拟盘小结  {date}  {datetime.now():%H:%M:%S}")
    print("=" * 66)
    print(f"总权益 {equity:>12,.2f}   持仓 {pv:>11,.2f}   现金 {acct.cash:>10,.2f}")
    print(f"起点   {init:>12,.2f}   盈亏 {equity - init:>+11,.2f}  ({equity / init - 1:+.2%})")

    base = store.get_meta("benchmark_base")
    idx = _sh_index()
    if base and idx:
        bench = idx / float(base) - 1
        print(f"上证    {idx:>12,.2f}   基准 {bench:>+11.2%}   超额 "
              f"{(equity / init - 1) - bench:>+7.2%}")

    # ---------------- 今日 T 交易 ---------------- #
    tt = [t for t in store.get_t_trades(200) if t["date"] == date]
    closed = [t for t in tt if t["status"] == "closed"]
    opened = [t for t in tt if t["status"] == "open"]
    carried = [t for t in tt if t["status"] == "carried"]

    print(f"\n【今日做T】{len(tt)} 笔  (已平 {len(closed)} · 未平 {len(opened)} · 隔夜 {len(carried)})")
    if closed:
        tot = sum(t["pnl"] or 0 for t in closed)
        win = sum(1 for t in closed if (t["pnl"] or 0) > 0)
        print(f"  已实现盈亏 {tot:+,.2f} 元   胜率 {win}/{len(closed)}")
        for t in closed:
            d = "正T" if t["direction"] == "positive" else "反T"
            print(f"    {d} {t['symbol']} {t['shares']}股  "
                  f"{t['open_time']}@{t['open_price']:.3f} → {t['close_time']}@{t['close_price']:.3f}  "
                  f"{t['pnl']:+,.2f}")

    if opened:
        legs_spots = get_tencent_spots([t["symbol"] for t in opened])
        float_tot = 0.0
        print("  未平仓腿（按现价估算）:")
        for t in opened:
            s = legs_spots.get(t["symbol"]) or {}
            px = s.get("最新价")
            if not px:
                print(f"    {t['symbol']} 取不到报价")
                continue
            gross, net = leg_float_pnl(t, px)
            float_tot += net
            adverse = (px / t["open_price"] - 1 if t["direction"] == "positive"
                       else 1 - px / t["open_price"])
            d = "正T" if t["direction"] == "positive" else "反T"
            print(f"    {d} {s.get('名称', t['symbol'])} {t['shares']}股 "
                  f"{t['open_time']}@{t['open_price']:.3f} 现价{px:.3f} "
                  f"反向{adverse:+.2%}  浮动 {net:+,.2f}")
        print(f"  浮动合计 {float_tot:+,.2f} 元")

    if carried:
        print("  ⚠️ 隔夜遗留腿（底仓已被改动，需人工处理）:")
        for t in carried:
            print(f"    {t['symbol']} {t['direction']} {t['shares']}股 — {t.get('note') or ''}")

    # ---------------- 做T经济性 ---------------- #
    from .intraday import MIN_EDGE, IntradayTEngine, net_edge

    print(f"\n【做T经济性】净利空间需 ≥{MIN_EDGE:.2%} 才放行")
    ok = blocked = tiny = 0
    for sym, p in sorted(pos.items()):
        s = spots.get(sym) or {}
        px = s.get("最新价") or p["avg_cost"]
        sh = IntradayTEngine.t_shares(p["shares"])
        if sh < 100:
            tiny += 1
            continue
        e = net_edge(px, sh)
        if e >= MIN_EDGE:
            ok += 1
        else:
            blocked += 1
            print(f"    🚫 {s.get('名称', sym):<12}{sh:>5}股×{px:>8.2f}="
                  f"{sh * px:>8,.0f}元  净利空间{e:+.2%}")
    print(f"  可做 {ok} 只 · 被拦 {blocked} 只 · 底仓不足 {tiny} 只")
    if blocked or tiny:
        print("  提示：单只名义金额太小时，5 元最低佣金会吃掉全部利润。"
              "集中持仓能改善这一点。")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
