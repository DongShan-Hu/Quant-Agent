"""对比均值回归 vs 趋势型做 T：同一个 VWAP 偏离信号，方向反过来做，看盈亏是否翻转。

均值回归版(intraday_replay.replay)：dev>=threshold 卖出、dev<=-threshold 买入（赌回归）。
趋势版(replay_trend)：            dev>=threshold 买入、dev<=-threshold 卖出（赌延续）。
两者触发阈值、平仓带、止损、费用口径完全一致，唯一区别是开仓方向镜像。

用法:
    py -3.12 -m quant_orchestrator.research.trend_vs_reversion
"""
from __future__ import annotations

import argparse

from ..log import get_logger
from ..paper import fees, store
from .intraday_replay_multi import load_all, run_multi, summarize

logger = get_logger(__name__)


def replay_trend(df, shares: int, threshold: float, close_band: float, stop: float) -> list[dict]:
    """趋势型：dev>=threshold 买入(押涨)、dev<=-threshold 卖出(押跌)。"""
    trades: list[dict] = []
    leg = None
    for _, row in df.iterrows():
        t, px, dev = row["time"], float(row["price"]), float(row["dev"])
        hm = int(str(t).replace(":", "")[:4]) if ":" in str(t) else int(str(t)[:4])

        if leg is not None:
            adverse = (1 - px / leg["open_px"]) if leg["dir"] == "long" else (px / leg["open_px"] - 1)
            reason = None
            if hm >= 1450:
                reason = "尾盘强平"
            elif adverse >= stop:
                reason = "止损"
            elif (leg["dir"] == "long" and dev <= close_band) or \
                 (leg["dir"] == "short" and dev >= -close_band):
                reason = "趋势衰竭"
            if reason:
                if leg["dir"] == "long":
                    cpx = px * (1 - fees.SLIPPAGE); ccost = fees.sell_cost(cpx * shares)
                    gross = (cpx - leg["open_px"]) * shares
                else:
                    cpx = px * (1 + fees.SLIPPAGE); ccost = fees.buy_cost(cpx * shares)
                    gross = (leg["open_px"] - cpx) * shares
                trades.append({**leg, "close_time": t, "close_px": cpx, "reason": reason,
                               "gross": gross, "pnl": gross - leg["open_cost"] - ccost})
                leg = None
            continue

        if not (935 <= hm <= 1130 or 1300 <= hm <= 1430):
            continue
        if dev >= threshold:
            opx = px * (1 + fees.SLIPPAGE)
            leg = {"dir": "long", "open_time": t, "open_px": opx,
                   "open_cost": fees.buy_cost(opx * shares)}
        elif dev <= -threshold:
            opx = px * (1 - fees.SLIPPAGE)
            leg = {"dir": "short", "open_time": t, "open_px": opx,
                   "open_cost": fees.sell_cost(opx * shares)}
    return trades


def run_trend(data, threshold: float, close_band: float, stop: float) -> list[dict]:
    trades = []
    for sym, (shares, frames) in data.items():
        for date, g in frames:
            ts = replay_trend(g, shares, threshold, close_band, stop)
            for t in ts:
                t.update(sym=sym, date=date, shares=shares)
                trades.append(t)
    return trades


def main() -> int:
    ap = argparse.ArgumentParser(description="均值回归 vs 趋势型做T 对比")
    ap.add_argument("--close-band", type=float, default=0.3)
    args = ap.parse_args()

    pos = store.get_positions()
    symbols = {s: (p["shares"] // 3) // 100 * 100 for s, p in pos.items()}
    symbols = {s: n for s, n in symbols.items() if n >= 100}

    print(f"拉取 {len(symbols)} 只持仓分钟数据…")
    data = load_all(symbols)
    n_days = sum(len(v[1]) for v in data.values())
    print(f"样本: {len(data)} 只、{n_days} 个「交易日×标的」\n")

    cb = args.close_band / 100
    print(f"{'阈值':>5}{'止损':>5}  {'均值回归盈亏':>13}  {'趋势盈亏':>13}  翻转?")
    print("-" * 52)
    for th in (0.4, 0.6, 0.8, 1.0, 1.2, 1.5):
        for st in (0.5, 1.0, 2.0):
            rev = summarize(run_multi(data, th / 100, cb, st / 100))
            trd = summarize(run_trend(data, th / 100, cb, st / 100))
            flip = "✓ 方向反了" if rev["pnl"] < 0 < trd["pnl"] else \
                   ("✗ 也不赚" if trd["pnl"] <= 0 else "部分翻转")
            print(f"{th:>4.1f}%{st:>4.1f}%  {rev['pnl']:>+13,.0f}  {trd['pnl']:>+13,.0f}  {flip}")

    # 汇总：趋势版最优
    best = None
    for th in (0.4, 0.6, 0.8, 1.0, 1.2, 1.5):
        for st in (0.5, 1.0, 2.0):
            trd = summarize(run_trend(data, th / 100, cb, st / 100))
            if best is None or trd["pnl"] > best[2]["pnl"]:
                best = (th, st, trd)
    print(f"\n趋势版最优: 阈值{best[0]}% 止损{best[1]}% → "
          f"{best[2]['n']} 笔 {best[2]['pnl']:+,.0f} 元  胜率 {best[2]['win_rate']:.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
