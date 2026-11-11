"""qlib as a validation service (回测 / 因子检验).

qlib is a quant LIBRARY, not an agent. We expose functions that a
"Quant Validator" agent can call as tools to sanity-check a qualitative call
from the Bull/Bear debate BEFORE it reaches the Risk Manager:

    backtest_signal(...)      -> quick non-overlapping event backtest (fast)
    backtest_signal_v2(...)   -> qlib proper backtest with TopkDropout + risk analysis
    factor_ic(...)            -> does the factor behind the thesis predict returns?

All return plain dicts (JSON-friendly) so they drop straight into an LLM tool
result.

Setup (one time):
    pip install pyqlib
    # refresh CN daily data from akshare (see scripts/refresh_qlib_data.py):
    py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --universe csi300
Docs: https://qlib.readthedocs.io/
"""

from __future__ import annotations

import os
from typing import Literal

_QLIB_INITED = False
_CN_DATA = os.getenv("QLIB_CN_DATA", os.path.expanduser("~/.qlib/qlib_data/cn_data"))


def _ensure_qlib() -> None:
    global _QLIB_INITED
    if _QLIB_INITED:
        return
    import qlib
    from qlib.constant import REG_CN

    qlib.init(provider_uri=_CN_DATA, region=REG_CN)
    _QLIB_INITED = True


def _to_qlib_symbol(symbol: str) -> str:
    """'600519' / '600519.SS' -> 'SH600519' (qlib CN instrument format).

    走 `_split_symbol` 而不是自己判首位数字：ETF/LOF（沪 5xx、深 1xx）和 B股
    用首位判断会落错市场（510200 曾被判成深市）。
    """
    from .akshare_vendor import _split_symbol

    code, market = _split_symbol(symbol)
    return f"{market.upper()}{code}"


def _clamp_dates(start: str, end: str) -> tuple[str, str, str]:
    """Clip [start, end] into qlib's actually-available calendar range.

    If you refreshed qlib data via refresh_qlib_data.py, the calendar will
    extend to the present. Otherwise the public snapshot ends ~2020-09.
    Returns (start, end, note).
    """
    from qlib.data import D

    cal = D.calendar()
    cal_min, cal_max = str(cal[0].date()), str(cal[-1].date())
    new_end = min(end, cal_max)
    new_start = max(start, cal_min)
    if new_start > new_end:  # requested window is entirely after available data
        new_start = cal_min
    note = ""
    if (new_start, new_end) != (start, end):
        note = f"date range clamped to available qlib data [{cal_min}..{cal_max}]"
    return new_start, new_end, note


# --------------------------------------------------------------------------- #
# Factor IC — unchanged, works fine
# --------------------------------------------------------------------------- #
def factor_ic(
    symbol: str,
    field: str = "Ref($close,-5)/$close-1",  # 5-day forward return as label
    factor: str = "($close-Mean($close,20))/Std($close,20)",  # z-score momentum
    start: str = "2022-01-01",
    end: str = "2026-12-31",
) -> dict:
    """Information Coefficient of a factor vs forward return for one instrument.

    Returns {ic_mean, ic_std, n} — a quick "does this signal have any edge?"
    check. This is intentionally single-name; for a cross-sectional factor test
    pass an instrument universe instead (see qlib examples/).
    """
    _ensure_qlib()
    from qlib.data import D

    inst = _to_qlib_symbol(symbol)
    start, end, note = _clamp_dates(start, end)
    df = D.features([inst], [factor, field], start_time=start, end_time=end)
    if df is None or df.empty:
        return {"error": "no data", "symbol": inst, "note": note}
    df.columns = ["factor", "fwd_ret"]
    df = df.dropna()
    ic = df["factor"].rolling(20).corr(df["fwd_ret"])
    # Build rolling IC series for charting
    rolling_ic = []
    for ts, val in ic.dropna().items():
        rolling_ic.append({"date": str(ts[1].date()) if hasattr(ts, '__getitem__') else str(ts), "ic": round(float(val), 4)})
    return {
        "symbol": inst,
        "factor": factor,
        "ic_mean": round(float(ic.mean()), 4),
        "ic_std": round(float(ic.std()), 4),
        "n": int(len(df)),
        "verdict": "edge" if abs(ic.mean()) > 0.03 else "weak/none",
        "note": note,
        "rolling_ic": rolling_ic,
    }


# --------------------------------------------------------------------------- #
# v1: Quick non-overlapping event backtest (fixed — no more overlap inflation)
# --------------------------------------------------------------------------- #
def backtest_signal(
    symbol: str,
    direction: Literal["long", "short"] = "long",
    start: str = "2022-01-01",
    end: str = "2026-12-31",
    hold_days: int = 5,
    cost_bps: float = 15.0,
) -> dict:
    """Non-overlapping event backtest: enter, hold N days, exit, wait for next.

    Fixes the original toy version's biggest flaw (overlapping positions inflated
    cumulative returns). Now each trade is discrete: enter on day T, exit on
    day T+hold_days, then the next entry is on T+hold_days+1 (no overlap).

    Transaction cost: round-trip cost_bps basis points (default 15bps = buy
    5bps + sell 10bps, approximating A-share commission + stamp duty).

    Returns {cum_return, annual_return, sharpe, max_drawdown, win_rate, trades}.
    """
    _ensure_qlib()
    import numpy as np
    from qlib.data import D

    inst = _to_qlib_symbol(symbol)
    start, end, note = _clamp_dates(start, end)
    px = D.features([inst], ["$close"], start_time=start, end_time=end)
    if px is None or px.empty:
        return {"error": "no data", "symbol": inst, "note": note}

    close = px["$close"].reset_index(drop=True)
    n = len(close)
    if n < hold_days + 1:
        return {"error": "not enough bars", "symbol": inst}

    # Non-overlapping trades: enter at i, exit at i+hold_days
    cost = cost_bps / 10000.0
    trade_returns = []
    i = 0
    while i + hold_days < n:
        entry = close.iloc[i]
        exit_ = close.iloc[i + hold_days]
        ret = exit_ / entry - 1.0
        if direction == "short":
            ret = -ret
        ret -= cost  # round-trip transaction cost
        trade_returns.append(ret)
        i += hold_days + 1  # skip to next non-overlapping entry

    if not trade_returns:
        return {"error": "no complete trades", "symbol": inst}

    rets = np.array(trade_returns)
    # Equity curve (compounded)
    equity = np.cumprod(1 + rets)
    cum_ret = float(equity[-1] - 1)
    max_dd = float(np.min(equity / np.maximum.accumulate(equity) - 1))

    # Annualized metrics (hold_days calendar days per trade, ~252 trading days/year)
    trades_per_year = 252 / (hold_days + 1)
    ann_ret = (1 + cum_ret) ** (trades_per_year / max(len(rets), 1)) - 1 if cum_ret > -1 else -1
    sharpe = float(rets.mean() / (rets.std() + 1e-9) * np.sqrt(trades_per_year))

    # Build equity curve for charting
    v1_equity = [{"trade": i + 1, "equity": round(float(equity[i]), 4)} for i in range(len(equity))]

    return {
        "symbol": inst,
        "direction": direction,
        "hold_days": hold_days,
        "cum_return": round(cum_ret, 4),
        "annual_return": round(ann_ret, 4),
        "sharpe": round(sharpe, 3),
        "max_drawdown": round(max_dd, 4),
        "win_rate": round(float((rets > 0).mean()), 3),
        "trades": int(len(rets)),
        "cost_bps": cost_bps,
        "period": f"{start}..{end}",
        "note": note + " (non-overlapping)" if note else "(non-overlapping)",
        "equity_curve": v1_equity,
    }


# --------------------------------------------------------------------------- #
# v2: qlib proper backtest with TopkDropoutStrategy + risk_analysis
# --------------------------------------------------------------------------- #
def backtest_signal_v2(
    symbol: str,
    direction: Literal["long", "short"] = "long",
    start: str = "2022-01-01",
    end: str = "2026-12-31",
    account: float = 1_000_000,
    benchmark: str = "SH000300",
) -> dict:
    """Proper qlib backtest using backtest_daily + risk_analysis.

    Uses qlib's SimulatorExecutor with TopkDropoutStrategy (topk=1, n_drop=0
    for single stock) and proper exchange simulation (commission, stamp duty,
    price limits). Returns annualized return, Sharpe (information_ratio),
    max_drawdown, and daily win_rate.

    This is the "real" backtest the validator should cite. For a quick sanity
    check, use backtest_signal() (v1) instead.

    Note: TopkDropoutStrategy with a single stock can only BUY (topk=1 always
    selects the stock), so short theses cannot be validated here — short
    direction returns an explicit error and callers should rely on v1.
    """
    _ensure_qlib()

    inst = _to_qlib_symbol(symbol)

    # TopkDropout(topk=1) always buys the single stock — it physically cannot
    # express a short. Fail fast with a clear message instead of silently
    # backtesting a LONG and mislabeling it as short validation.
    if direction == "short":
        return {
            "error": "v2 (TopkDropout) cannot short a single stock; rely on v1",
            "symbol": inst,
            "direction": direction,
        }

    start, end, note = _clamp_dates(start, end)

    # qlib backtest engine needs a few days of "look-ahead" after end_time
    # for trade execution. Trim 5 trading days off the end to avoid IndexError.
    import pandas as pd
    from qlib.data import D

    full_cal = D.calendar(start_time=start, end_time=end)
    if full_cal is None or len(full_cal) == 0:
        return {"error": "no calendar data", "symbol": inst, "note": note}
    if len(full_cal) > 10:
        # Use dates up to 5 days before the last available
        end = str(full_cal[-5].date())
        note = (note + "; " if note else "") + f"end trimmed to {end} for backtest look-ahead"

    # Create prediction DataFrame: MultiIndex (instrument, datetime) -> score
    cal = D.calendar(start_time=start, end_time=end)
    dates = pd.DatetimeIndex(cal)
    pred_data = pd.DataFrame(
        {"score": 1.0 if direction == "long" else -1.0},
        index=pd.MultiIndex.from_product([[inst], dates], names=["instrument", "datetime"]),
    )

    try:
        from qlib.contrib.evaluate import backtest_daily, risk_analysis
    except ImportError as exc:
        return {"error": f"qlib contrib not available: {exc}", "symbol": inst}

    # Strategy config: topk=1, n_drop=0 (hold the single stock)
    strategy_config = {
        "class": "TopkDropoutStrategy",
        "module_path": "qlib.contrib.strategy.signal_strategy",
        "kwargs": {
            "signal": pred_data,
            "topk": 1,
            "n_drop": 0,
        },
    }

    # Exchange config: A-share costs
    # open_cost: buy commission ~0.025% (promotional) to 0.05%
    # close_cost: sell commission + stamp duty ~0.1% + 0.05%
    exchange_kwargs = {
        "freq": "day",
        "limit_threshold": 0.095,  # A-share daily price limit ±10% (ST ±5%)
        "deal_price": "close",
        "open_cost": 0.0005,
        "close_cost": 0.0015,
        "min_cost": 5,
    }

    try:
        report_normal, positions_normal = backtest_daily(
            start_time=start,
            end_time=end,
            strategy=strategy_config,
            account=account,
            benchmark=benchmark,
            exchange_kwargs=exchange_kwargs,
        )
    except Exception as exc:
        return {"error": f"backtest failed: {type(exc).__name__}: {exc}", "symbol": inst, "note": note}

    if report_normal is None or report_normal.empty:
        return {"error": "backtest returned empty report", "symbol": inst, "note": note}

    # Extract daily returns from report
    # report_normal columns: ['return', 'bench', 'cost', 'total_cost', ...]
    if "return" not in report_normal.columns:
        return {"error": "unexpected report format", "symbol": inst, "note": note}

    daily_returns = report_normal["return"].dropna()

    # Run qlib's risk analysis (annualized, mode='product' for compounded)
    try:
        risk = risk_analysis(daily_returns, freq="day", mode="product")
    except Exception:
        # Fallback: manual calculation
        import numpy as np
        cum = (1 + daily_returns).cumprod()
        risk = {
            "annualized_return": float(cum.iloc[-1] ** (238 / len(daily_returns)) - 1),
            "information_ratio": float(daily_returns.mean() / (daily_returns.std() + 1e-9) * np.sqrt(238)),
            "max_drawdown": float((cum / cum.cummax() - 1).min()),
        }

    # Bench returns for comparison
    bench_ret = report_normal.get("bench", pd.Series(dtype=float)).dropna()
    bench_cum = float((1 + bench_ret).prod() - 1) if len(bench_ret) > 0 else None

    # Win rate (daily)
    win_rate = float((daily_returns > 0).mean()) if len(daily_returns) > 0 else 0.0

    # Total cumulative return
    cum_return = float((1 + daily_returns).prod() - 1)

    # Extract risk metrics
    if isinstance(risk, dict):
        ann_ret = risk.get("annualized_return", 0)
        sharpe = risk.get("information_ratio", 0)
        max_dd = risk.get("max_drawdown", 0)
    else:
        # risk_analysis returns a DataFrame
        r = risk["risk"] if "risk" in risk.columns else risk.iloc[:, 0]
        ann_ret = float(r.get("annualized_return", 0))
        sharpe = float(r.get("information_ratio", 0))
        max_dd = float(r.get("max_drawdown", 0))

    # Build equity curve for charting
    equity_curve = []
    cum = (1 + daily_returns).cumprod()
    for ts, val in cum.items():
        equity_curve.append({"date": str(ts.date()) if hasattr(ts, 'date') else str(ts), "equity": round(float(val), 4)})

    bench_curve = []
    if len(bench_ret) > 0:
        bench_cum = (1 + bench_ret).cumprod()
        for ts, val in bench_cum.items():
            bench_curve.append({"date": str(ts.date()) if hasattr(ts, 'date') else str(ts), "equity": round(float(val), 4)})

    return {
        "symbol": inst,
        "direction": direction,
        "engine": "qlib_backtest_daily",
        "cum_return": round(cum_return, 4),
        "annual_return": round(ann_ret, 4),
        "sharpe": round(sharpe, 3),
        "max_drawdown": round(max_dd, 4),
        "win_rate": round(win_rate, 3),
        "trading_days": int(len(daily_returns)),
        "bench_cum_return": round(float((1 + bench_ret).prod() - 1), 4) if len(bench_ret) > 0 else None,
        "account": account,
        "period": f"{start}..{end}",
        "note": note,
        "equity_curve": equity_curve,
        "bench_curve": bench_curve,
    }
