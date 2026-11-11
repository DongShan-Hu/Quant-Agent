"""趋势择时基线回测 —— 先验证「择时」这个动作本身有没有价值，再谈 AI 择时。

用上证指数日线，测几类经典趋势择时规则（均线、动量），对比买入持有：
关键看择时能不能**躲过暴跌、压低最大回撤、提升夏普**。

规则全部只用 T-1 及以前的信息（信号后移一天），无未来函数。
空仓时现金 0 收益（保守）。暂不计交易成本，先看"毛"价值。

用法:
    py -3.12 -m quant_orchestrator.research.timing_backtest
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from ..log import get_logger

logger = get_logger(__name__)


def fetch_index(symbol: str = "sh000001") -> pd.DataFrame:
    import akshare as ak

    df = ak.stock_zh_index_daily(symbol=symbol)
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df = df.dropna(subset=["close"]).sort_values("date").reset_index(drop=True)
    return df


def metrics(ret: pd.Series) -> dict:
    ret = ret.dropna()
    if ret.empty:
        return {"annual": 0.0, "vol": 0.0, "sharpe": 0.0, "mdd": 0.0, "cum": 0.0}
    cum = (1 + ret).prod() - 1
    annual = float(ret.mean()) * 252
    vol = float(ret.std()) * np.sqrt(252)
    sharpe = annual / vol if vol > 0 else 0.0
    dd = 1 - (1 + ret).cumprod() / (1 + ret).cumprod().cummax()
    mdd = float(dd.max())
    return {"cum": cum, "annual": annual, "vol": vol, "sharpe": sharpe, "mdd": mdd}


def backtest(close: pd.Series, signal: pd.Series) -> pd.Series:
    """signal=True 持有指数，False 空仓。用前一日信号决定当日持仓（无未来函数）。"""
    ret = close.pct_change(fill_method=None)
    pos = signal.shift(1).fillna(False).astype(bool)
    return ret * pos


def ma_signal(close: pd.Series, n: int) -> pd.Series:
    return close > close.rolling(n).mean()


def momentum_signal(close: pd.Series, m: int) -> pd.Series:
    return close.pct_change(m, fill_method=None) > 0


def main() -> int:
    ap = argparse.ArgumentParser(description="趋势择时基线回测")
    ap.add_argument("--symbol", default="sh000001")
    ap.add_argument("--start", default="2006-01-01")
    args = ap.parse_args()

    df = fetch_index(args.symbol)
    df = df[df["date"] >= args.start].reset_index(drop=True)
    close = df["close"]
    print(f"数据: {args.symbol}  {df['date'].min().date()} ~ {df['date'].max().date()}  "
          f"共 {len(df)} 个交易日\n")

    # 买入持有
    bh = metrics(close.pct_change(fill_method=None))

    print(f"{'策略':<20}{'累计收益':>10}{'年化':>9}{'波动率':>9}{'夏普':>7}{'最大回撤':>9}")
    print("-" * 66)
    print(f"{'买入持有(基准)':<18}{bh['cum']:>+10.1%}{bh['annual']:>+9.1%}"
          f"{bh['vol']:>9.1%}{bh['sharpe']:>7.2f}{bh['mdd']:>9.1%}")

    # 均线择时
    for n in (10, 20, 60, 120, 250):
        sig = ma_signal(close, n)
        m = metrics(backtest(close, sig))
        print(f"{'MA'+str(n)+' 择时':<18}{m['cum']:>+10.1%}{m['annual']:>+9.1%}"
              f"{m['vol']:>9.1%}{m['sharpe']:>7.2f}{m['mdd']:>9.1%}")

    # 动量择时
    for mw in (20, 60, 120):
        sig = momentum_signal(close, mw)
        m = metrics(backtest(close, sig))
        print(f"{'动量'+str(mw)+'日 择时':<18}{m['cum']:>+10.1%}{m['annual']:>+9.1%}"
              f"{m['vol']:>9.1%}{m['sharpe']:>7.2f}{m['mdd']:>9.1%}")

    print("\n说明: 择时价值看两点——最大回撤是否显著降低、夏普是否提升。"
          "累计收益略低可接受，因为躲过熊市本身就值钱。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
