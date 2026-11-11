"""可交易股票池构建 + 流动性分档.

扩到全市场后，「能不能买到」和「买了亏多少滑点」变成第一位的问题。
沪深300 里几乎不用管，全市场里不管就会把回测跑成幻想。

三道过滤（都基于**截至当日**的数据，无未来函数）：
  1. 历史长度  —— Alpha158 最长窗口 60 天；次新股特征全是噪声
  2. 流动性    —— 按滚动成交额的横截面分位剔除最差的一批
  3. 停牌/异常 —— 收盘价缺失或成交量为 0

流动性分档给出每只票的滑点，喂给 `exchange.TieredSlippageExchange`。
分位数而不是绝对金额：数据是前复权的，历史成交额被系统性缩小，
用固定的「日均 X 千万」阈值会把早年的票全砍掉。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..log import get_logger

logger = get_logger(__name__)

# 分位 -> 滑点。粗档，不追求精确 —— 目的是让小盘股的成本别再被当成大盘股。
# 单边滑点：最活跃的一档 0.05%，最差的一档 0.5%（往返就是 1%）。
SLIPPAGE_TIERS = (
    (0.80, 0.0005),   # 成交额排名前 20%
    (0.50, 0.0010),   # 20%~50%
    (0.25, 0.0025),   # 50%~75%
    (0.00, 0.0050),   # 最差 25%
)


def trailing_amount(qlib_dir, instruments: list[str], start: str, end: str,
                    window: int = 20) -> pd.DataFrame:
    """滚动 `window` 日平均成交额（用 close×volume 近似），index=日期, columns=股票。"""
    from qlib.data import D

    pad = (pd.Timestamp(start) - pd.Timedelta(days=window * 3)).strftime("%Y-%m-%d")
    df = D.features(instruments, ["$close * $volume"], start_time=pad, end_time=end)
    if df is None or df.empty:
        return pd.DataFrame()
    amt = df.iloc[:, 0].unstack(level="instrument").sort_index()
    return amt.rolling(window, min_periods=max(5, window // 2)).mean()


def slippage_map(amount_row: pd.Series) -> dict[str, float]:
    """某一天的成交额横截面 -> {股票: 滑点}。"""
    s = amount_row.dropna()
    if s.empty:
        return {}
    pct = s.rank(pct=True)
    out: dict[str, float] = {}
    for sym, p in pct.items():
        for lo, slip in SLIPPAGE_TIERS:
            if p >= lo:
                out[sym] = slip
                break
    return out


def tradable(qlib_dir, instruments: list[str], date: str,
             min_bars: int = 500, drop_illiquid_pct: float = 0.20) -> list[str]:
    """`date` 当天可交易的股票池。

    `drop_illiquid_pct` 是按滚动成交额剔除的最差比例（0.20 = 砍掉最差 20%）。
    """
    from . import alpha_model as am

    pool = am.stock_universe(qlib_dir, min_bars=min_bars)
    if drop_illiquid_pct <= 0:
        return pool

    amt = trailing_amount(qlib_dir, pool, date, date)
    if amt.empty:
        logger.warning("%s 取不到成交额，跳过流动性过滤", date)
        return pool
    row = amt.iloc[-1].dropna()
    row = row[row > 0]
    if row.empty:
        return pool
    keep = row[row.rank(pct=True) > drop_illiquid_pct].index.tolist()
    logger.info("%s 可交易池: %d → %d 只（剔除成交额最差 %.0f%%）",
                date, len(pool), len(keep), drop_illiquid_pct * 100)
    return keep


def summarize_liquidity(amount_row: pd.Series) -> str:
    """把某日成交额分布压成一行，便于人工判断阈值是否合理。"""
    s = amount_row.dropna()
    if s.empty:
        return "无数据"
    q = s.quantile([0.05, 0.25, 0.5, 0.75, 0.95])
    return (f"n={len(s)}  5%={q.iloc[0]:,.0f}  25%={q.iloc[1]:,.0f}  "
            f"中位={q.iloc[2]:,.0f}  75%={q.iloc[3]:,.0f}  95%={q.iloc[4]:,.0f}")
