"""OHLCV data-quality validation (P1 guard, tested without network)."""

import pandas as pd
import pytest

from quant_orchestrator.adapters.akshare_vendor import _validate_ohlcv


def _make_df(n: int, close: float = 100.0, last_date: str = "2024-04-09") -> pd.DataFrame:
    dates = pd.date_range(end=last_date, periods=n, freq="B")
    return pd.DataFrame({
        "Date": dates,
        "Open": close,
        "High": close * 1.01,
        "Low": close * 0.99,
        "Close": close,
        "Volume": 10_000,
    })


def test_valid_data_passes():
    _validate_ohlcv(_make_df(30), "600519", "2024-04-10")  # must not raise


def test_empty_df_is_skipped():
    _validate_ohlcv(pd.DataFrame(columns=["Date", "Close"]), "600519", "2024-04-10")


def test_too_few_rows_rejected():
    from tradingagents.dataflows.errors import NoMarketDataError

    with pytest.raises(NoMarketDataError, match="only 3 rows"):
        _validate_ohlcv(_make_df(3), "600519", "2024-04-10")


def test_non_positive_close_rejected():
    from tradingagents.dataflows.errors import NoMarketDataError

    df = _make_df(10)
    df.loc[3, "Close"] = 0.0
    with pytest.raises(NoMarketDataError, match="non-positive Close"):
        _validate_ohlcv(df, "600519", "2024-04-10")


def test_stale_data_rejected():
    from tradingagents.dataflows.errors import NoMarketDataError

    # latest row 2024-04-09, requesting 2024-06-01 -> 53 days stale (> 15)
    with pytest.raises(NoMarketDataError, match="stale"):
        _validate_ohlcv(_make_df(30), "600519", "2024-06-01")


def test_staleness_within_tolerance_passes():
    # 10 days stale <= default max_stale_days=15
    _validate_ohlcv(_make_df(30, last_date="2024-04-01"), "600519", "2024-04-11")
