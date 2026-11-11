"""分钟级回放：把做T规则在真实分钟数据上重跑一遍.

**为什么需要**：光看"今天做了3笔全亏"回答不了任何问题 —— 分不清是
规则本身没用、还是引擎因为各种限制漏掉了本该赚钱的机会。
回放能同时给出：触发了几次、每次做了会怎样、以及**没做成的那些本来能赚多少**。

规则和 `paper/intraday.py` 保持一致：
    正T: 偏离VWAP > +阈值  → 卖出，回落到 +回归带内买回
    反T: 偏离VWAP < -阈值  → 买入，回升到 -回归带内卖出
    止损: 反向走 stop 就认赔      强平: 14:50
费用用 `paper/fees.py` 的真实口径（佣金/印花税/双边滑点/5元最低佣金）。

用法:
    py -3.12 -m quant_orchestrator.research.intraday_replay            # 当前持仓
    py -3.12 -m quant_orchestrator.research.intraday_replay --threshold 0.6
    py -3.12 -m quant_orchestrator.research.intraday_replay --sweep    # 阈值扫描
"""

from __future__ import annotations

import argparse

import pandas as pd

from ..adapters.tencent_spot import fetch_intraday_minutes, get_tencent_spots
from ..log import get_logger
from ..paper import fees, store

logger = get_logger(__name__)


def minute_frame(symbol: str) -> pd.DataFrame | None:
    """当日分钟序列 + 逐分钟累计VWAP（和实盘引擎用的是同一个口径）。"""
    df = fetch_intraday_minutes(symbol)
    if df is None or df.empty:
        return None
    df = df.copy()
    df["vwap"] = df["cum_amount"] / (df["cum_volume"] * 100).replace(0, pd.NA)
    df["vwap"] = df["vwap"].ffill()
    df = df.dropna(subset=["vwap", "price"])
    df["dev"] = df["price"] / df["vwap"] - 1.0
    return df


def replay(df: pd.DataFrame, shares: int, threshold: float, close_band: float,
           stop: float, allow_positive: bool = True, allow_reverse: bool = True) -> list[dict]:
    """在一天的分钟序列上跑规则，返回每笔完整交易。"""
    trades: list[dict] = []
    leg = None
    for _, row in df.iterrows():
        t, px, dev = row["time"], float(row["price"]), float(row["dev"])
        hm = int(str(t).replace(":", "")[:4]) if ":" in str(t) else int(str(t)[:4])

        if leg is not None:
            adverse = (px / leg["open_px"] - 1 if leg["dir"] == "positive"
                       else 1 - px / leg["open_px"])
            reason = None
            if hm >= 1450:
                reason = "尾盘强平"
            elif adverse >= stop:
                reason = "止损"
            elif (leg["dir"] == "positive" and dev <= close_band) or \
                 (leg["dir"] == "reverse" and dev >= -close_band):
                reason = "回归平仓"
            if reason:
                if leg["dir"] == "positive":
                    cpx = px * (1 + fees.SLIPPAGE); ccost = fees.buy_cost(cpx * shares)
                    gross = (leg["open_px"] - cpx) * shares
                else:
                    cpx = px * (1 - fees.SLIPPAGE); ccost = fees.sell_cost(cpx * shares)
                    gross = (cpx - leg["open_px"]) * shares
                trades.append({**leg, "close_time": t, "close_px": cpx,
                               "reason": reason, "gross": gross,
                               "pnl": gross - leg["open_cost"] - ccost})
                leg = None
            continue

        if not (935 <= hm <= 1130 or 1300 <= hm <= 1430):
            continue
        if dev >= threshold and allow_positive:
            opx = px * (1 - fees.SLIPPAGE)
            leg = {"dir": "positive", "open_time": t, "open_px": opx,
                   "open_cost": fees.sell_cost(opx * shares)}
        elif dev <= -threshold and allow_reverse:
            opx = px * (1 + fees.SLIPPAGE)
            leg = {"dir": "reverse", "open_time": t, "open_px": opx,
                   "open_cost": fees.buy_cost(opx * shares)}
    return trades


def run(symbols: dict[str, int], threshold: float, close_band: float, stop: float,
        allow_positive: bool = True, allow_reverse: bool = True, verbose: bool = True) -> dict:
    names = get_tencent_spots(list(symbols))
    rows, total, n_trades = [], 0.0, 0
    for sym, shares in symbols.items():
        if shares < 100:
            continue
        df = minute_frame(sym)
        if df is None or len(df) < 30:
            continue
        ts = replay(df, shares, threshold, close_band, stop, allow_positive, allow_reverse)
        pnl = sum(t["pnl"] for t in ts)
        total += pnl
        n_trades += len(ts)
        name = (names.get(sym) or {}).get("名称", sym)
        rows.append({"sym": sym, "name": name, "shares": shares, "n": len(ts),
                     "pnl": pnl, "trades": ts,
                     "max_dev": float(df["dev"].max()), "min_dev": float(df["dev"].min())})
        if verbose and ts:
            print(f"\n  {name}({sym}) {shares}股  {len(ts)}笔  合计 {pnl:+,.1f}")
            for t in ts:
                d = "正T" if t["dir"] == "positive" else "反T"
                print(f"    {d} {t['open_time']}@{t['open_px']:.3f} → "
                      f"{t['close_time']}@{t['close_px']:.3f} [{t['reason']}] {t['pnl']:+,.1f}")
    return {"rows": rows, "total": total, "n_trades": n_trades}


def main() -> int:
    ap = argparse.ArgumentParser(description="做T规则的分钟级当日回放")
    ap.add_argument("--threshold", type=float, default=1.2, help="偏离阈值 %%")
    ap.add_argument("--close-band", type=float, default=0.3, help="回归带 %%")
    ap.add_argument("--stop", type=float, default=1.0, help="止损 %%")
    ap.add_argument("--sweep", action="store_true", help="扫描阈值/止损组合")
    args = ap.parse_args()

    pos = store.get_positions()
    symbols = {s: (p["shares"] // 3) // 100 * 100 for s, p in pos.items()}
    symbols = {s: n for s, n in symbols.items() if n >= 100}
    print(f"回放标的 {len(symbols)} 只（底仓1/3、满100股）")

    if not args.sweep:
        res = run(symbols, args.threshold / 100, args.close_band / 100, args.stop / 100)
        print(f"\n{'=' * 60}")
        print(f"阈值{args.threshold}% 回归带{args.close_band}% 止损{args.stop}%："
              f"{res['n_trades']} 笔，合计 {res['total']:+,.1f} 元")
        return 0

    print(f"\n{'阈值':>6}{'止损':>6}{'笔数':>6}{'合计盈亏':>11}   "
          f"{'仅正T':>10}{'仅反T':>10}")
    for th in (0.4, 0.6, 0.8, 1.0, 1.2, 1.5):
        for st in (0.5, 1.0, 2.0):
            a = run(symbols, th / 100, args.close_band / 100, st / 100, verbose=False)
            p = run(symbols, th / 100, args.close_band / 100, st / 100,
                    allow_reverse=False, verbose=False)
            r = run(symbols, th / 100, args.close_band / 100, st / 100,
                    allow_positive=False, verbose=False)
            print(f"{th:>5.1f}%{st:>5.1f}%{a['n_trades']:>6}{a['total']:>+11,.0f}"
                  f"{p['total']:>+10,.0f}{r['total']:>+10,.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
