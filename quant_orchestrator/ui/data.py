"""Cached data fetchers for the dashboard (akshare, TTL-based)."""

from __future__ import annotations

from datetime import datetime, timedelta

import streamlit as st

from quant_orchestrator.agents.market_regime import classify_regime
from quant_orchestrator.adapters.akshare_vendor import (
    _daily_normalized,
    _skip_eastmoney,
    _split_symbol,
)


@st.cache_data(ttl=300, show_spinner=False)
def cached_regime():
    return classify_regime()


@st.cache_data(ttl=60, show_spinner=False)
def cached_spot(sym: str):
    from quant_orchestrator.adapters.akshare_vendor import get_akshare_spot
    return get_akshare_spot(sym)


@st.cache_data(ttl=300, show_spinner=False)
def fetch_kline(symbol: str, days: int = 180):
    code, market = _split_symbol(symbol)
    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=days + 60)).strftime("%Y-%m-%d")
    df = _daily_normalized(code, market, start, end)
    if df is None or df.empty:
        return None
    df = df.tail(days).reset_index(drop=True)
    df["date"] = df["date"].astype(str)
    return df


@st.cache_data(ttl=300, show_spinner=False)
def fetch_index(days: int = 120):
    import akshare as ak
    try:
        # stock_zh_index_daily returns FULL history in akshare>=1.18 (no date
        # params) — slice locally.
        df = ak.stock_zh_index_daily(symbol="sh000001")
        if df is not None and not df.empty:
            df = df.tail(days)
            df["date"] = df["date"].astype(str)
            return df
    except Exception:
        pass
    return None


@st.cache_data(ttl=300, show_spinner=False)
def fetch_fund_flow(symbol: str):
    if _skip_eastmoney():
        return None
    import akshare as ak
    code, market = _split_symbol(symbol)
    try:
        df = ak.stock_individual_fund_flow(stock=code, market=market)
        if df is not None and not df.empty:
            df = df.tail(30)
            return df
    except Exception:
        pass
    return None
