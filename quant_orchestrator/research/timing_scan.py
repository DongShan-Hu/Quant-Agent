"""扫 KHunter 4 个择时策略在大盘指数上的持/空择时价值。

把"个股买卖点"策略降维用在大盘：is_buy→持有指数、is_sell→空仓，
逐日滚动调用（use_prev_day_signal=True，信号后移一天，绝对无未来函数），
对比买入持有，看哪几个策略真能压低回撤/提升夏普。

用法:
    py -3.12 -m quant_orchestrator.research.timing_scan
"""
from __future__ import annotations

import argparse

import pandas as pd

from ..log import get_logger
from ..screener import timing as st
from .timing_backtest import fetch_index, metrics

logger = get_logger(__name__)

LOOKBACK = 120          # 策略最长 lookback（海龟 20 日 ATR/通道 + 余量）
STRATEGIES = ("turtle", "bollinger", "rsi", "support")


def scan_strategy(index_df: pd.DataFrame, name: str) -> pd.Series:
    """逐日滚动，返回每天是否持仓的 Series（index 与 index_df 对齐）。"""
    strat = st.build([name])[name]
    pos = False
    entry = 0.0
    hold = [False] * len(index_df)

    for i in range(LOOKBACK, len(index_df)):
        window = index_df.iloc[:i + 1].reset_index(drop=True)
        # 关键：清掉 TechnicalIndicators 的跨日缓存。缓存键不含数据，
        # 复用策略对象逐日调用会让第二天起拿到第一天的指标值（NOTICE.md 记过的坑）。
        st._reset_indicator_cache(strat)
        pos_arg = {"buy_price": entry, "quantity": 100} if pos else None
        try:
            r = strat.get_timing_result(window.copy(), position=pos_arg,
                                        cash=1_000_000.0, use_prev_day_signal=True)
        except Exception as exc:
            logger.debug("%s 第%d日异常: %s", name, i, exc)
            r = None
        if r is not None:
            if not pos and r.is_buy:
                pos = True
                entry = float(window.iloc[-1]["open"])
            elif pos and r.is_sell:
                pos = False
        if i + 1 < len(index_df):
            hold[i + 1] = pos          # T 日信号 → T+1 日持仓

    return pd.Series(hold, index=index_df.index)


def main() -> int:
    ap = argparse.ArgumentParser(description="扫 KHunter 择时策略在大盘上的价值")
    ap.add_argument("--symbol", default="sh000001")
    ap.add_argument("--start", default="2006-01-01")
    args = ap.parse_args()

    df = fetch_index(args.symbol)
    df = df[df["date"] >= args.start].reset_index(drop=True)
    close = df["close"]
    ret = close.pct_change(fill_method=None)

    print(f"数据: {args.symbol} {df['date'].min().date()} ~ {df['date'].max().date()} "
          f"共 {len(df)} 交易日\n")

    bh = metrics(ret)
    print(f"{'策略':<14}{'累计':>9}{'年化':>8}{'波动率':>8}{'夏普':>7}{'最大回撤':>9}")
    print("-" * 58)
    print(f"{'买入持有':<14}{bh['cum']:>+9.1%}{bh['annual']:>+8.1%}"
          f"{bh['vol']:>8.1%}{bh['sharpe']:>7.2f}{bh['mdd']:>9.1%}")

    for name in STRATEGIES:
        hold = scan_strategy(df, name)
        m = metrics(ret * hold)
        print(f"{name:<14}{m['cum']:>+9.1%}{m['annual']:>+8.1%}"
              f"{m['vol']:>8.1%}{m['sharpe']:>7.2f}{m['mdd']:>9.1%}")

    print("\n说明: 择时价值看最大回撤是否显著降低、夏普是否提升。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
