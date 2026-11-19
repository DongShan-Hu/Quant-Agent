"""分钟级指标（向量化、只用当时以前的数据）。实盘和历史回放走同一份代码，胜率才可信。

输入：多日连续的 1 分钟表，列 datetime, close, volume, amount（可选 high, low）。
输出：逐分钟加上
    vwap      分时均价线（个股/ETF = 当日累计成交额/成交量；指数 = 当日价格算术平均）
    dev       现价偏离分时均线
    chg       涨跌幅（相对昨收）
    rsi       1 分钟 RSI(14)
    speed3/5  3/5 分钟涨速
    vol_ratio3 最近 3 分钟成交量 / 此前每分钟均量×3
    pullback  距日内最高回落
    ma20_5m   5 分钟 MA20（当日内按 5 分钟采样、不跨日）
    cross_up_vwap / cross_up_ma  刚向上突破分时均线 / 5 分钟 MA20
    stabilized 不再创新低（本分钟没有继续下跌，且不低于此前 3 分钟最低）
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..adapters.tencent_spot import volume_multiplier


def add(df: pd.DataFrame, is_index: bool = False, prev_close_today: float | None = None) -> pd.DataFrame:
    df = df.sort_values("datetime").reset_index(drop=True).copy()
    for c in ("high", "low"):
        # 腾讯当日分时没有分钟高低点；和历史库拼起来时这两列是空的，用收盘价补
        df[c] = df[c].fillna(df["close"]) if c in df else df["close"]
    df["day"] = df["datetime"].dt.date
    g = df.groupby("day", sort=False)

    if is_index:
        df["vwap"] = g["close"].transform(lambda s: s.expanding().mean())
    else:
        cv = g["volume"].cumsum()
        ca = g["amount"].cumsum()
        df["vwap"] = (ca / cv.where(cv > 0)).groupby(df["day"]).ffill()
        df["vwap"] = df["vwap"].fillna(df["close"])
    df["dev"] = df["close"] / df["vwap"] - 1

    last_close = g["close"].last()
    prev = last_close.shift(1)
    if prev_close_today is not None and len(last_close):
        prev.iloc[-1] = prev_close_today
    df["prev_close"] = df["day"].map(prev)
    df["chg"] = df["close"] / df["prev_close"] - 1

    diff = g["close"].diff()
    up = diff.clip(lower=0).groupby(df["day"]).transform(lambda s: s.rolling(14, min_periods=6).mean())
    dn = (-diff.clip(upper=0)).groupby(df["day"]).transform(lambda s: s.rolling(14, min_periods=6).mean())
    df["rsi"] = np.where((up + dn) > 0, 100 * up / (up + dn), 50.0)
    df.loc[up.isna(), "rsi"] = np.nan

    for n in (3, 5):
        df[f"speed{n}"] = df["close"] / g["close"].shift(n) - 1
    vol3 = g["volume"].transform(lambda s: s.rolling(3).sum())
    before = g["volume"].transform(lambda s: s.shift(3).rolling(20, min_periods=3).mean())
    df["vol_ratio3"] = vol3 / (3 * before.where(before > 0))

    df["day_high"] = g["high"].cummax()
    df["day_low"] = g["low"].cummin()
    df["pullback"] = df["close"] / df["day_high"] - 1

    # 当日高点出现后的局部波段高点（仅统计高点之后近 30 分钟，防止早盘尖刺把全天倒 T 锁死）
    bar_idx = g.cumcount()
    is_new_high = df["high"] >= (df["day_high"] - 1e-9)
    peak_idx = bar_idx.where(is_new_high).groupby(df["day"], sort=False).ffill()
    df["day_high_age"] = (bar_idx - peak_idx).fillna(0).astype(int)
    wave_id = (df["day_high_age"] == 0).groupby(df["day"], sort=False).cumsum()
    df["wave_high"] = df.groupby(["day", wave_id], sort=False)["high"].transform(
        lambda s: s.iloc[1:].rolling(30, min_periods=1).max().reindex(s.index)
    )
    df["wave_pullback"] = df["close"] / df["wave_high"] - 1

    # 5 分钟 MA20：仅当日内每 5 分钟取一个点、取最近 20 个，避免隔夜跳空扭曲均线
    df["ma20_5m"] = g["close"].transform(lambda s: sum(s.shift(5 * k) for k in range(20)) / 20)

    g2 = df.groupby("day", sort=False)
    prev_c, prev_v, prev_m = g2["close"].shift(1), g2["vwap"].shift(1), g2["ma20_5m"].shift(1)
    df["cross_up_vwap"] = (df["close"] > df["vwap"]) & (prev_c <= prev_v)
    df["cross_up_ma"] = (df["close"] > df["ma20_5m"]) & (prev_c <= prev_m)
    low3 = g["close"].transform(lambda s: s.shift(1).rolling(3).min())
    df["stabilized"] = (df["close"] >= prev_c) & (df["close"] >= low3)   # PDF：不再创新低
    df["hm"] = df["datetime"].dt.hour * 100 + df["datetime"].dt.minute
    return df


def from_tencent(minutes: pd.DataFrame, date: str) -> pd.DataFrame:
    """腾讯当日分时（time, price, cum_volume, cum_amount(元)）→ 统一格式。"""
    m = minutes[minutes["time"] <= "1500"].copy()
    m["datetime"] = pd.to_datetime(date + " " + m["time"].str[:2] + ":" + m["time"].str[2:4])
    m["close"] = m["price"].astype(float)
    mult = volume_multiplier(m)
    m["volume"] = (m["cum_volume"].diff().fillna(m["cum_volume"]) * mult).clip(lower=0)
    m["amount"] = m["cum_amount"].diff().fillna(m["cum_amount"]).clip(lower=0)
    return m[["datetime", "close", "volume", "amount"]].drop_duplicates("datetime", keep="last")
