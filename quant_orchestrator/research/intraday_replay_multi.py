"""多日分钟回放：用新浪近 N 天 1 分钟数据验证做 T 规则有没有正期望。

单日回放(intraday_replay.py)只有 1 天样本，回答不了"规则能不能赚钱"。
这里拉新浪最近约 7~10 个交易日的 1 分钟数据，把做 T 规则逐日重跑，
统计：笔数、总盈亏、胜率、盈亏比，并做阈值/止损网格扫描。

费用用 paper/fees.py 的真实口径（佣金/印花税/双边滑点/5元最低佣金），
规则和 paper/intraday.py 完全一致。

用法:
    py -3.12 -m quant_orchestrator.research.intraday_replay_multi              # 默认阈值
    py -3.12 -m quant_orchestrator.research.intraday_replay_multi --sweep      # 网格扫描
"""
from __future__ import annotations

import argparse

import pandas as pd

from ..adapters.tencent_spot import _tencent_symbol
from ..log import get_logger
from ..paper import store
from .intraday_replay import replay

logger = get_logger(__name__)


def fetch_minutes(symbol: str) -> pd.DataFrame | None:
    """拉新浪 1 分钟数据（最近约 7~10 个交易日）。"""
    import akshare as ak

    tsym = _tencent_symbol(symbol)
    df = ak.stock_zh_a_minute(symbol=tsym, period="1")
    if df is None or df.empty:
        return None
    df = df.copy()
    for c in ("open", "high", "low", "close", "volume", "amount"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["day"] = pd.to_datetime(df["day"])
    return df


def daily_frames(df: pd.DataFrame) -> list[tuple[str, pd.DataFrame]]:
    """按交易日切分，每天算累计 VWAP + 偏离度，转成 replay 需要的列。"""
    out = []
    for date, g in df.groupby(df["day"].dt.date):
        g = g.sort_values("day").reset_index(drop=True)
        cum_amt = g["amount"].cumsum()
        cum_vol = g["volume"].cumsum()                   # 新浪 volume 单位已是股
        vwap = (cum_amt / cum_vol.replace(0, pd.NA)).ffill()
        g = g.assign(vwap=vwap, price=g["close"])
        g = g.assign(dev=g["price"] / g["vwap"] - 1.0)
        g = g.assign(time=g["day"].dt.strftime("%H:%M"))
        g = g.dropna(subset=["price", "vwap", "dev"])
        if len(g) >= 30:
            out.append((str(date), g))
    return out


def load_all(symbols: dict[str, int]) -> dict[str, tuple[int, list]]:
    """一次拉齐所有标的的分钟数据，扫描时复用（避免重复网络请求）。"""
    data: dict[str, tuple[int, list]] = {}
    for sym, shares in symbols.items():
        if shares < 100:
            continue
        df = fetch_minutes(sym)
        if df is None or df.empty:
            continue
        frames = daily_frames(df)
        if frames:
            data[sym] = (shares, frames)
    return data


def run_multi(data, threshold: float, close_band: float, stop: float,
              allow_positive: bool = True, allow_reverse: bool = True) -> list[dict]:
    trades = []
    for sym, (shares, frames) in data.items():
        for date, g in frames:
            ts = replay(g, shares, threshold, close_band, stop,
                        allow_positive, allow_reverse)
            for t in ts:
                t.update(sym=sym, date=date, shares=shares)
                trades.append(t)
    return trades


def summarize(trades: list[dict]) -> dict:
    if not trades:
        return {"n": 0, "pnl": 0.0, "win_rate": 0.0, "avg": 0.0,
                "avg_win": 0.0, "avg_loss": 0.0}
    pnls = [t["pnl"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    return {
        "n": len(pnls),
        "pnl": sum(pnls),
        "win_rate": len(wins) / len(pnls),
        "avg": sum(pnls) / len(pnls),
        "avg_win": (sum(wins) / len(wins)) if wins else 0.0,
        "avg_loss": (sum(losses) / len(losses)) if losses else 0.0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="做T规则的多日分钟回放")
    ap.add_argument("--threshold", type=float, default=1.2, help="偏离阈值 %%")
    ap.add_argument("--close-band", type=float, default=0.3, help="回归带 %%")
    ap.add_argument("--stop", type=float, default=1.0, help="止损 %%")
    ap.add_argument("--sweep", action="store_true", help="扫描阈值/止损组合")
    args = ap.parse_args()

    pos = store.get_positions()
    symbols = {s: (p["shares"] // 3) // 100 * 100 for s, p in pos.items()}
    symbols = {s: n for s, n in symbols.items() if n >= 100}

    print(f"拉取 {len(symbols)} 只持仓的分钟数据…")
    data = load_all(symbols)
    n_days = sum(len(v[1]) for v in data.values())
    print(f"可用: {len(data)} 只、共 {n_days} 个「交易日×标的」样本")

    if not args.sweep:
        trades = run_multi(data, args.threshold / 100, args.close_band / 100, args.stop / 100)
        s = summarize(trades)
        print(f"\n{'=' * 62}")
        print(f"阈值{args.threshold}% 回归带{args.close_band}% 止损{args.stop}%")
        print(f"  笔数 {s['n']}  总盈亏 {s['pnl']:+,.1f} 元  胜率 {s['win_rate']:.0%}  "
              f"平均每笔 {s['avg']:+,.1f}")
        if s["n"]:
            print(f"  平均盈利 {s['avg_win']:+,.1f} / 平均亏损 {s['avg_loss']:+,.1f}")
        return 0

    print(f"\n{'阈值':>5}{'止损':>5}{'笔数':>6}{'总盈亏':>10}{'胜率':>7}{'平均/笔':>9}  "
          f"{'仅正T':>9}{'仅反T':>9}")
    results = []
    for th in (0.4, 0.6, 0.8, 1.0, 1.2, 1.5):
        for st in (0.5, 1.0, 2.0):
            a = summarize(run_multi(data, th / 100, args.close_band / 100, st / 100))
            p = summarize(run_multi(data, th / 100, args.close_band / 100, st / 100,
                                    allow_reverse=False))
            r = summarize(run_multi(data, th / 100, args.close_band / 100, st / 100,
                                    allow_positive=False))
            results.append((th, st, a, p, r))
            print(f"{th:>4.1f}%{st:>4.1f}%{a['n']:>6}{a['pnl']:>+10,.0f}"
                  f"{a['win_rate']:>7.0%}{a['avg']:>+9,.1f}"
                  f"{p['pnl']:>+9,.0f}{r['pnl']:>+9,.0f}")

    # 找最优组合
    best = max(results, key=lambda x: x[2]["pnl"])
    print(f"\n最优（按总盈亏）: 阈值{best[0]}% 止损{best[1]}% → "
          f"{best[2]['n']} 笔 {best[2]['pnl']:+,.0f} 元")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
