"""V2.2 确定性日线特征与异动偏离指标计算（严格零未来函数：仅使用 <= t 的历史数据）。

V2.2 审计修补：
  - 精确涨跌停判定：按主板四舍五入分位 exact_lu/ld 结合价位档位判定，消除 3~5 元低价股 0.095 误判；
  - 停牌股对齐：按个股自身 10/30 根前的真实日期 date[t-10] 查基准指数区间涨幅，防止停牌造成个股与指数窗口错位；
  - 保留 dev_10d / dev_10d_prev / dev_30d / base_roll_next_10d_chg / is_one_word_ld / volume。
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _ema(arr: np.ndarray, span: int) -> np.ndarray:
    alpha = 2.0 / (span + 1.0)
    out = np.empty_like(arr, dtype=np.float64)
    if len(arr) == 0:
        return out
    out[0] = arr[0]
    for i in range(1, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def prepare_benchmark_map(bench_df: pd.DataFrame | None) -> dict[str, dict[str, float]]:
    """把基准指数日线预计算为 {date: {close, chg, ret_10d, ret_30d, ma10, ma20, ma20_slope}}。"""
    if bench_df is None or bench_df.empty:
        return {}
    b = bench_df.sort_values("date").reset_index(drop=True).copy()
    c = b["close"].astype(float)
    b["chg"] = c.pct_change()
    b["ret_10d"] = c.pct_change(10)
    b["ret_30d"] = c.pct_change(30)
    b["ma10"] = c.rolling(10).mean()
    b["ma20"] = c.rolling(20).mean()
    b["ma20_slope"] = b["ma20"] - b["ma20"].shift(5)
    out: dict[str, dict[str, float]] = {}
    for r in b.to_dict("records"):
        out[str(r["date"])] = {
            k: (None if isinstance(v, float) and np.isnan(v) else v)
            for k, v in r.items() if k != "date"
        }
    return out


def _exact_limit_mask(px: np.ndarray, prev_close: np.ndarray, direction: int) -> np.ndarray:
    """精确 A 股主板 10% 涨跌停判定（兼顾 3~5 元低价股防误判与前复权 0.01 微差）。"""
    valid = prev_close > 0
    if direction > 0:
        exact_lu = np.floor(prev_close * 110.0 + 0.5) / 100.0
        chg = np.where(valid, px / prev_close - 1.0, 0.0)
        low_px = prev_close < 10.0
        return valid & np.where(low_px, (px >= exact_lu - 0.005) | (chg >= 0.0985), chg >= 0.0975)
    exact_ld = np.floor(prev_close * 90.0 + 0.5) / 100.0
    chg = np.where(valid, px / prev_close - 1.0, 0.0)
    low_px = prev_close < 10.0
    return valid & np.where(low_px, (px <= exact_ld + 0.005) | (chg <= -0.0985), chg <= -0.0975)


def compute_daily_indicators(
    df: pd.DataFrame,
    bench_map: dict[str, dict[str, float]] | None = None,
) -> pd.DataFrame:
    """输入按 date 升序的日线 DataFrame（date, open, high, low, close, volume）。"""
    if df is None or df.empty:
        return pd.DataFrame()
    d = df.sort_values("date").reset_index(drop=True).copy()
    close = d["close"].astype(float).to_numpy()
    open_ = d["open"].astype(float).to_numpy()
    high = d["high"].astype(float).to_numpy()
    low = d["low"].astype(float).to_numpy()
    vol = d["volume"].astype(float).to_numpy()
    n = len(d)

    prev_close = np.empty(n, dtype=np.float64)
    prev_close[0] = np.nan
    prev_close[1:] = close[:-1]
    chg = np.where(prev_close > 0, close / prev_close - 1.0, np.nan)

    is_lu_b = _exact_limit_mask(close, prev_close, +1)
    is_ld_b = _exact_limit_mask(close, prev_close, -1)
    is_lu = is_lu_b.astype(np.int32)
    is_ld = is_ld_b.astype(np.int32)
    hit_lu = _exact_limit_mask(high, prev_close, +1)
    hit_ld = _exact_limit_mask(low, prev_close, -1)
    open_lu = _exact_limit_mask(open_, prev_close, +1)
    open_ld = _exact_limit_mask(open_, prev_close, -1)
    is_one_word_lu = hit_lu & open_lu & (high == low)
    is_one_word_ld = hit_ld & open_ld & (high == low)

    s_lu = pd.Series(is_lu)
    s_ld = pd.Series(is_ld)
    s_close = pd.Series(close)
    s_vol = pd.Series(vol)
    s_amt = pd.Series(close * vol)

    d["prev_close"] = prev_close
    d["chg"] = chg
    d["open_gap"] = np.where(prev_close > 0, open_ / prev_close - 1.0, np.nan)
    d["low_pct"] = np.where(prev_close > 0, low / prev_close - 1.0, np.nan)
    d["high_pct"] = np.where(prev_close > 0, high / prev_close - 1.0, np.nan)
    d["is_lu"] = is_lu
    d["is_ld"] = is_ld
    d["is_one_word_lu"] = is_one_word_lu
    d["is_one_word_ld"] = is_one_word_ld

    d["lu_5d"] = s_lu.rolling(5, min_periods=1).sum().astype(int)
    d["lu_10d"] = s_lu.rolling(10, min_periods=1).sum().astype(int)
    d["lu_20d"] = s_lu.rolling(20, min_periods=1).sum().astype(int)
    d["ld_5d"] = s_ld.rolling(5, min_periods=1).sum().astype(int)

    streak = np.zeros(n, dtype=np.int32)
    for i in range(n):
        streak[i] = (streak[i - 1] + 1) if (i > 0 and is_lu[i]) else int(is_lu[i])
    d["lu_streak"] = streak

    d["ret_3d"] = s_close.pct_change(3)
    d["ret_5d"] = s_close.pct_change(5)
    d["ret_10d"] = s_close.pct_change(10)
    d["ret_10d_prev"] = d["ret_10d"].shift(1)
    d["ret_20d"] = s_close.pct_change(20)
    d["ret_30d"] = s_close.pct_change(30)

    # V2.2：按个股自身起止日期对齐基准指数累计涨幅（防停牌错位）
    if bench_map:
        dates = d["date"].astype(str).tolist()
        b_r10 = np.full(n, np.nan, dtype=float)
        b_r30 = np.full(n, np.nan, dtype=float)
        for i in range(n):
            b_now = (bench_map.get(dates[i]) or {}).get("close")
            if b_now is None or b_now <= 0:
                continue
            if i >= 10:
                b_10 = (bench_map.get(dates[i - 10]) or {}).get("close")
                if b_10 and b_10 > 0:
                    b_r10[i] = b_now / b_10 - 1.0
                else:
                    r10_fb = (bench_map.get(dates[i]) or {}).get("ret_10d")
                    if r10_fb is not None:
                        b_r10[i] = float(r10_fb)
            if i >= 30:
                b_30 = (bench_map.get(dates[i - 30]) or {}).get("close")
                if b_30 and b_30 > 0:
                    b_r30[i] = b_now / b_30 - 1.0
                else:
                    r30_fb = (bench_map.get(dates[i]) or {}).get("ret_30d")
                    if r30_fb is not None:
                        b_r30[i] = float(r30_fb)
        d["dev_10d"] = np.where(np.isnan(b_r10), d["ret_10d"], d["ret_10d"] - b_r10)
        d["dev_30d"] = np.where(np.isnan(b_r30), d["ret_30d"], d["ret_30d"] - b_r30)
    else:
        d["dev_10d"] = d["ret_10d"]
        d["dev_30d"] = d["ret_30d"]
    d["dev_10d_prev"] = d["dev_10d"].shift(1)
    d["base_roll_next_10d_chg"] = pd.Series(chg).shift(9)
    d["base_rolled_today_10d_chg"] = pd.Series(chg).shift(10)

    for m in (5, 10, 20, 30, 60):
        d[f"ma{m}"] = s_close.rolling(m, min_periods=m).mean()
    d["ma5_slope"] = d["ma5"] - d["ma5"].shift(1)
    d["ma20_slope"] = d["ma20"] - d["ma20"].shift(3)
    d["ma_bull"] = (
        (d["ma5"] > d["ma10"])
        & (d["ma10"] > d["ma20"])
        & (d["ma20"] > d["ma60"])
        & (d["ma20_slope"] > 0)
    )
    d["dist_ma5"] = d["close"] / d["ma5"] - 1.0
    d["dist_ma10"] = d["close"] / d["ma10"] - 1.0
    d["dist_ma20"] = d["close"] / d["ma20"] - 1.0

    ma5_vol_prev = s_vol.shift(1).rolling(5, min_periods=3).mean()
    d["ma5_vol_prev"] = ma5_vol_prev
    d["vol_ratio"] = np.where(ma5_vol_prev > 0, vol / ma5_vol_prev, np.nan)
    d["amount_yuan"] = s_amt
    d["ma5_amount_yi"] = s_amt.rolling(5, min_periods=3).mean() / 1e8

    ema12 = _ema(close, 12)
    ema26 = _ema(close, 26)
    diff = ema12 - ema26
    dea = _ema(diff, 9)
    hist = (diff - dea) * 2.0
    d["macd_diff"] = diff
    d["macd_dea"] = dea
    d["macd_hist"] = hist
    prev_hist = pd.Series(hist).shift(1).to_numpy()
    d["macd_above_zero_shrinking"] = (
        (diff > 0)
        & (dea > 0)
        & (
            ((hist < 0) & (hist > prev_hist))
            | ((hist >= 0) & (prev_hist < 0))
            | ((hist >= 0) & (hist <= 0.08 * np.maximum(np.abs(diff), 0.01)))
        )
    )

    d["high_10d"] = pd.Series(high).rolling(10, min_periods=3).max()
    d["high_20d"] = pd.Series(high).rolling(20, min_periods=5).max()
    d["low_10d"] = pd.Series(low).rolling(10, min_periods=3).min()

    days_since_lu = np.full(n, 999, dtype=np.int32)
    last_lu = -999
    for i in range(n):
        if is_lu[i]:
            last_lu = i
        if last_lu >= 0:
            days_since_lu[i] = i - last_lu
    d["days_since_lu"] = days_since_lu

    overhead = np.full(n, np.nan, dtype=np.float64)
    typ = (high + low + close * 2.0) / 4.0
    decay = np.power(0.95, np.arange(59, -1, -1))
    for i in range(19, n):
        start = max(0, i - 59)
        w = vol[start:i + 1] * decay[-(i - start + 1):]
        tot = w.sum()
        if tot > 0:
            above = w[typ[start:i + 1] > close[i] * 1.015].sum()
            overhead[i] = above / tot
    d["overhead_supply_pct"] = overhead

    dbl_top = np.zeros(n, dtype=bool)
    for i in range(20, n):
        win_h = high[i - 12:i + 1]
        peak = win_h.max()
        if peak <= 0 or peak < high[i - 20:i + 1].max() * 0.995:
            continue
        if close[i] <= close[i - 15] * 1.15:
            continue
        near_idx = np.where(win_h >= peak * 0.992)[0]
        if len(near_idx) >= 2 and (near_idx[-1] - near_idx[0]) >= 2:
            if near_idx[-1] >= len(win_h) - 3 and close[i] < peak * 0.985:
                dbl_top[i] = True
    d["is_double_top"] = dbl_top
    return d


def latest_feature_snapshot(df_ind: pd.DataFrame) -> dict | None:
    if df_ind is None or df_ind.empty:
        return None
    row = df_ind.iloc[-1]
    out = {}
    for k, v in row.items():
        if isinstance(v, (np.bool_, bool)):
            out[k] = bool(v)
        elif isinstance(v, (np.integer, int)):
            out[k] = int(v)
        elif isinstance(v, (np.floating, float)):
            out[k] = None if np.isnan(v) else round(float(v), 6)
        else:
            out[k] = str(v)
    return out
