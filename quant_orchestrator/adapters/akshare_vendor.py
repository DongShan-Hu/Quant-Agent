"""AKShare data vendor for TradingAgents (A-share / 中国 A 股).

TradingAgents ships only US/global vendors (yfinance, alpha_vantage, fred...).
This module implements the SAME contract its dataflows expect so A-share data
can be plugged into the existing `VENDOR_METHODS` routing table with zero
changes to any agent.

The contract (verified against tradingagents/dataflows/y_finance.py):
    a vendor function takes plain args (symbol, start_date "yyyy-mm-dd",
    end_date "yyyy-mm-dd", ...) and RETURNS A FORMATTED STRING
    (a "# header\\n" block followed by CSV) that is fed straight into the
    LLM analyst prompt. It does NOT return a raw DataFrame.

Register these with `register_akshare.py`.

Requires: pip install akshare
Docs: https://akshare.akfamily.xyz/
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta

from .cache import disk_cache

try:
    import akshare as ak
except ImportError as exc:  # pragma: no cover - dependency guard
    raise ImportError(
        "akshare is required for A-share data. Install it with `pip install akshare`."
    ) from exc


def _skip_eastmoney() -> bool:
    """True when the user knows eastmoney is blocked and wants to skip it.

    Saves ~5s per data call on blocked networks. Set QO_SKIP_EASTMONEY=1 in .env.
    """
    return os.getenv("QO_SKIP_EASTMONEY", "").strip().lower() in ("1", "true", "yes", "on")


# --------------------------------------------------------------------------- #
# Symbol helpers
# --------------------------------------------------------------------------- #
def _split_symbol(symbol: str) -> tuple[str, str]:
    """Normalize a ticker into (6-digit-code, market).

    Accepts the conventions TradingAgents / yfinance use as well as bare codes:
        '600519.SS' / '600519.SH' / 'sh600519' / '600519'  -> ('600519', 'sh')
        '000001.SZ' / 'sz000001' / '000001'                -> ('000001', 'sz')

    Market is inferred from the leading digit when no suffix is present:
        6 -> Shanghai (sh);  0/3 -> Shenzhen (sz);  8/4 -> Beijing (bj).
    """
    s = symbol.strip().upper().replace("SH", "").replace("SZ", "").replace("BJ", "")
    for suffix in (".SS", ".SH", ".SZ", ".BJ"):
        s = s.replace(suffix, "")
    code = "".join(ch for ch in s if ch.isdigit())[:6].zfill(6)

    up = symbol.strip().upper()
    if ".SS" in up or ".SH" in up or up.startswith("SH"):
        market = "sh"
    elif ".SZ" in up or up.startswith("SZ"):
        market = "sz"
    elif ".BJ" in up or up.startswith("BJ"):
        market = "bj"
    elif code.startswith(("5", "6", "9")):
        # 6=沪主板/科创688, 5=沪市ETF/LOF(510/512/515/588…), 9=沪B
        market = "sh"
    elif code.startswith(("0", "1", "2", "3")):
        # 0=深主板, 3=创业板, 1=深市ETF/LOF(159/16x/18x), 2=深B
        market = "sz"
    else:
        market = "bj"   # 4/8 开头 = 北交所
    return code, market


def _to_akshare_date(d: str) -> str:
    """'2024-01-31' -> '20240131' (AKShare's yyyymmdd convention)."""
    return datetime.strptime(d, "%Y-%m-%d").strftime("%Y%m%d")


def _header(title: str, rows: int) -> str:
    return (
        f"# {title}\n"
        f"# Total records: {rows}\n"
        f"# Data retrieved on: {datetime.now():%Y-%m-%d %H:%M:%S}\n"
        f"# Source: AKShare (A-share)\n\n"
    )


# --------------------------------------------------------------------------- #
# core_stock_apis  ->  get_stock_data
# --------------------------------------------------------------------------- #
def _daily_eastmoney(code: str, start: str, end: str):
    """东方财富日线 (push2his). Fast/rich but blocked on some networks/IPs."""
    return ak.stock_zh_a_hist(
        symbol=code, period="daily",
        start_date=_to_akshare_date(start), end_date=_to_akshare_date(end),
        adjust="qfq",  # 前复权，回测/技术分析口径一致
    )


def _daily_sina(code: str, market: str, start: str, end: str):
    """新浪日线 (fallback). Different columns; normalized below."""
    df = ak.stock_zh_a_daily(
        symbol=f"{market}{code}",
        start_date=_to_akshare_date(start), end_date=_to_akshare_date(end),
        adjust="qfq",
    )
    # Sina cols: date,open,high,low,close,volume,amount,outstanding_share,turnover
    # -> rename to a stable Chinese schema so downstream prompts look consistent.
    return df.rename(columns={
        "date": "日期", "open": "开盘", "high": "最高", "low": "最低",
        "close": "收盘", "volume": "成交量", "amount": "成交额", "turnover": "换手率",
    })


def get_akshare_stock(symbol: str, start_date: str, end_date: str) -> str:
    """Daily OHLCV for an A-share, front-adjusted (前复权).

    Mirrors get_YFin_data_online: returns "# header\\n" + CSV. Tries eastmoney
    first (unless QO_SKIP_EASTMONEY=1), then falls back to sina.
    """
    code, market = _split_symbol(symbol)
    df = None
    errors = []

    sources = []
    if not _skip_eastmoney():
        sources.append(("eastmoney", lambda: _daily_eastmoney(code, start_date, end_date)))
    sources.append(("sina", lambda: _daily_sina(code, market, start_date, end_date)))

    for name, fetch in sources:
        try:
            df = fetch()
            if df is not None and not df.empty:
                break
        except Exception as exc:  # ConnectionError, endpoint changes, etc.
            errors.append(f"{name}: {type(exc).__name__}")
            df = None
    if df is None or df.empty:
        # Match TA's "no data" convention so the router degrades cleanly.
        detail = "; ".join(errors) if errors else "empty result"
        return _header(f"Stock data for {symbol} from {start_date} to {end_date}", 0) + \
            f"NO_DATA: all A-share sources failed ({detail})."
    return _header(
        f"Stock data for {code} from {start_date} to {end_date}", len(df)
    ) + df.round(3).to_csv(index=False)


# --------------------------------------------------------------------------- #
# technical_indicators  ->  get_indicators
# TradingAgents computes indicators via stockstats but loads OHLCV from yfinance,
# which doesn't serve bare A-share codes. This version loads A-share OHLCV (with
# the same eastmoney->sina fallback) and runs stockstats on it.
# --------------------------------------------------------------------------- #
_EN_COLS = {
    "日期": "date", "开盘": "open", "收盘": "close", "最高": "high",
    "最低": "low", "成交量": "volume", "成交额": "amount", "换手率": "turnover",
}


@disk_cache(prefix="daily_ohlcv")
def _daily_normalized(code: str, market: str, start: str, end: str):
    """OHLCV DataFrame with lowercase english cols (date/open/high/low/close/volume)
    for stockstats, respecting QO_SKIP_EASTMONEY.

    Results are disk-cached (TTL, default 4h — see adapters/cache.py) because
    one analyze() run requests the same series from indicators, the validator
    and the dashboard. Set QO_CACHE=0 to bypass.
    """
    def _sina():
        return ak.stock_zh_a_daily(
            symbol=f"{market}{code}",
            start_date=_to_akshare_date(start), end_date=_to_akshare_date(end), adjust="qfq")

    sources = []
    if not _skip_eastmoney():
        sources.append(lambda: _daily_eastmoney(code, start, end))
    sources.append(_sina)

    for fetch in sources:
        try:
            df = fetch()
            if df is not None and not df.empty:
                return df.rename(columns=_EN_COLS)
        except Exception:
            continue
    return None


def get_akshare_indicator(symbol: str, indicator: str, curr_date: str, look_back_days: int) -> str:
    """Compute a stockstats technical indicator (e.g. 'macd', 'rsi_14',
    'close_50_sma', 'boll') over the look-back window for an A-share."""
    from stockstats import wrap  # TradingAgents dependency

    code, market = _split_symbol(symbol)
    end_dt = datetime.strptime(curr_date, "%Y-%m-%d")
    # Pull extra history so long indicators (200 SMA) have enough bars.
    start = (end_dt - timedelta(days=int(look_back_days) + 300)).strftime("%Y-%m-%d")
    df = _daily_normalized(code, market, start, curr_date)
    if df is None or df.empty:
        return _header(f"{indicator} for {code}", 0) + "NO_DATA: could not load A-share OHLCV."
    try:
        dates = df["date"].astype(str).tolist()          # keep dates OUTSIDE stockstats
        sdf = wrap(df.copy())
        values = sdf[indicator]                           # trigger stockstats compute
        import pandas as pd
        out = pd.DataFrame({"date": dates, indicator: list(values)}).tail(int(look_back_days))
    except Exception as exc:
        return _header(f"{indicator} for {code}", 0) + f"NO_DATA: indicator '{indicator}' failed ({exc})."
    return _header(
        f"{indicator} for {code} over last {look_back_days} days", len(out)
    ) + out.round(4).to_csv(index=False)


# --------------------------------------------------------------------------- #
# load_ohlcv replacement for A-shares.
# Several TradingAgents internals (market_data_validator, stockstats_utils) call
# `load_ohlcv(symbol, curr_date)` DIRECTLY (bypassing the vendor router) and it
# is hardcoded to yfinance, which can't serve bare CN codes. register_akshare
# monkeypatches those call sites to use this for A-share symbols.
# --------------------------------------------------------------------------- #
def is_ashare(symbol: str) -> bool:
    """True for A-share tickers: '600519', 'sh600519', '600519.SS', '000001.SZ'."""
    return bool(re.fullmatch(r"(?:sh|sz|bj)?\d{6}(?:\.(?:SS|SH|SZ|BJ))?", symbol.strip(), re.I))


def load_ashare_ohlcv(symbol: str, curr_date: str):
    """A-share OHLCV in TradingAgents' load_ohlcv schema:
    columns Date(datetime), Open, High, Low, Close, Volume; filtered to curr_date.

    Validates data quality: rejects stale, empty, or corrupt data.
    """
    import pandas as pd

    code, market = _split_symbol(symbol)
    end_dt = datetime.strptime(curr_date, "%Y-%m-%d")
    start = (end_dt - timedelta(days=5 * 365)).strftime("%Y-%m-%d")  # ~5y history
    df = _daily_normalized(code, market, start, curr_date)
    if df is None or df.empty:
        from tradingagents.dataflows.errors import NoMarketDataError
        raise NoMarketDataError(symbol, code, "akshare returned no rows")
    out = pd.DataFrame({
        "Date": pd.to_datetime(df["date"]),
        "Open": pd.to_numeric(df["open"], errors="coerce"),
        "High": pd.to_numeric(df["high"], errors="coerce"),
        "Low": pd.to_numeric(df["low"], errors="coerce"),
        "Close": pd.to_numeric(df["close"], errors="coerce"),
        "Volume": pd.to_numeric(df["volume"], errors="coerce"),
    }).dropna(subset=["Close"]).reset_index(drop=True)
    out = out[out["Date"] <= end_dt].reset_index(drop=True)

    # --- Data quality validation ---
    _validate_ohlcv(out, symbol, curr_date)

    return out


def _validate_ohlcv(df, symbol: str, curr_date: str, max_stale_days: int = 15) -> None:
    """Reject corrupt/stale OHLCV data before it reaches the LLM analysts.

    Checks:
      1. Enough rows for meaningful analysis (>= 5)
      2. No zero/negative close prices (data corruption)
      3. Latest row isn't too far before curr_date (stale data)
    """
    import pandas as pd

    if df.empty:
        return  # already handled upstream

    # 1) Minimum rows
    if len(df) < 5:
        from tradingagents.dataflows.errors import NoMarketDataError
        raise NoMarketDataError(symbol, symbol, f"only {len(df)} rows, need >= 5")

    # 2) Price sanity: close must be positive
    bad_prices = df[df["Close"] <= 0]
    if len(bad_prices) > 0:
        from tradingagents.dataflows.errors import NoMarketDataError
        raise NoMarketDataError(
            symbol, symbol,
            f"{len(bad_prices)} rows with non-positive Close price"
        )

    # 3) Staleness: latest date vs requested date
    latest = df["Date"].max()
    stale_days = (pd.Timestamp(curr_date) - latest).days
    if stale_days > max_stale_days:
        from tradingagents.dataflows.errors import NoMarketDataError
        raise NoMarketDataError(
            symbol, symbol,
            f"latest row is {latest.date()}, {stale_days} days before requested "
            f"{curr_date} (stale)"
        )


# --------------------------------------------------------------------------- #
# 盘口 / 资金流  ->  extra tools (你架构图里的 "盘口/成交量/资金")
# These are A-share-specific and have no yfinance equivalent; expose them as
# additional tools rather than overriding an existing method.
# --------------------------------------------------------------------------- #
def get_akshare_orderbook(symbol: str) -> str:
    """实时买卖五档盘口 + 最新价/量。仅盘中有效。东财源。"""
    code, _ = _split_symbol(symbol)
    if _skip_eastmoney():
        return _header(f"Realtime order book (盘口) for {code}", 0) + "NO_DATA: eastmoney skipped."
    df = ak.stock_bid_ask_em(symbol=code)
    return _header(f"Realtime order book (盘口) for {code}", len(df)) + df.to_csv(index=False)


def get_akshare_fund_flow(symbol: str) -> str:
    """个股资金流向（主力/超大单/大单净流入）。东财源。"""
    code, market = _split_symbol(symbol)
    if _skip_eastmoney():
        return _header(f"Fund flow (资金流) for {code}", 0) + "NO_DATA: eastmoney skipped."
    df = ak.stock_individual_fund_flow(stock=code, market=market)
    if df is None or df.empty:
        return _header(f"Fund flow (资金流) for {code}", 0) + "NO_DATA"
    return _header(f"Fund flow (资金流) for {code}", len(df)) + df.tail(20).to_csv(index=False)


# --------------------------------------------------------------------------- #
# fundamental_data  ->  get_fundamentals
# --------------------------------------------------------------------------- #
def get_akshare_fundamentals(symbol: str, *_args, **_kwargs) -> str:
    """财务摘要指标（营收/净利/ROE/毛利率等）。eastmoney 源，取不到则优雅降级。"""
    code, _ = _split_symbol(symbol)
    if _skip_eastmoney():
        return _header(f"Fundamentals for {code}", 0) + "NO_DATA: eastmoney skipped."
    try:
        df = ak.stock_financial_abstract(symbol=code)
    except Exception as exc:
        return _header(f"Fundamentals for {code}", 0) + f"NO_DATA: fundamentals source failed ({type(exc).__name__})."
    if df is None or df.empty:
        return _header(f"Fundamentals for {code}", 0) + "NO_DATA"
    return _header(f"Fundamentals (财务摘要) for {code}", len(df)) + df.to_csv(index=False)


# --------------------------------------------------------------------------- #
# news_data  ->  get_news
# --------------------------------------------------------------------------- #
def get_akshare_news(symbol: str, *_args, **_kwargs) -> str:
    """个股新闻（东方财富）。eastmoney 源，取不到则优雅降级。"""
    code, _ = _split_symbol(symbol)
    if _skip_eastmoney():
        return _header(f"News for {code}", 0) + "NO_DATA: eastmoney skipped."
    try:
        df = ak.stock_news_em(symbol=code)
    except Exception as exc:
        return _header(f"News for {code}", 0) + f"NO_DATA: news source failed ({type(exc).__name__})."
    if df is None or df.empty:
        return _header(f"News for {code}", 0) + "NO_DATA"
    cols = [c for c in ("发布时间", "新闻标题", "新闻内容", "文章来源") if c in df.columns]
    return _header(f"News for {code}", len(df)) + df[cols].head(30).to_csv(index=False)


def get_akshare_global_news(curr_date=None, *_args, **_kwargs) -> str:
    """全球/宏观财经快讯(东财)。news_data 类别的第二个方法,取不到则优雅降级。"""
    if _skip_eastmoney():
        return _header("Global finance news", 0) + "NO_DATA: eastmoney skipped."
    try:
        df = ak.stock_info_global_em()  # 东财全球财经快讯
        if df is None or df.empty:
            return _header("Global finance news", 0) + "NO_DATA"
        cols = [c for c in ("标题", "摘要", "发布时间") if c in df.columns]
        cols = cols or list(df.columns)[:3]
        return _header("Global finance news (全球财经快讯)", len(df)) + df[cols].head(15).to_csv(index=False)
    except Exception as exc:
        return _header("Global finance news", 0) + f"NO_DATA: global news source failed ({type(exc).__name__})."


# --------------------------------------------------------------------------- #
# fundamental_data 类别的其余方法:资产负债表/现金流/利润表/内部交易。
# 都用东财报表接口,取不到则优雅降级(返回字符串,绝不 raise)。
# --------------------------------------------------------------------------- #
def _em_sym(symbol: str) -> str:
    code, market = _split_symbol(symbol)
    return f"{market.upper()}{code}"  # e.g. SH600519 / SZ000001


def _statement(symbol: str, fetch, label: str) -> str:
    if _skip_eastmoney():
        return _header(f"{label} for {symbol}", 0) + "NO_DATA: eastmoney skipped."
    try:
        df = fetch(symbol=_em_sym(symbol))
        if df is None or df.empty:
            return _header(f"{label} for {symbol}", 0) + "NO_DATA"
        return _header(f"{label} for {symbol}", len(df)) + df.head(2).to_csv(index=False)
    except Exception as exc:
        return _header(f"{label} for {symbol}", 0) + f"NO_DATA: {type(exc).__name__}"


def get_akshare_balance_sheet(symbol: str, *_a, **_k) -> str:
    return _statement(symbol, ak.stock_balance_sheet_by_report_em, "Balance sheet (资产负债表)")


def get_akshare_cashflow(symbol: str, *_a, **_k) -> str:
    return _statement(symbol, ak.stock_cash_flow_sheet_by_report_em, "Cash flow (现金流量表)")


def get_akshare_income_statement(symbol: str, *_a, **_k) -> str:
    return _statement(symbol, ak.stock_profit_sheet_by_report_em, "Income statement (利润表)")


def get_akshare_insider_transactions(symbol: str, *_a, **_k) -> str:
    """A股无可靠的内部人交易公开接口,优雅返回 NO_DATA(不崩)。"""
    code, _ = _split_symbol(symbol)
    return _header(f"Insider transactions for {code}", 0) + "NO_DATA: not available for A-shares."


# --------------------------------------------------------------------------- #
# Realtime snapshot for the watcher (lightweight, no LLM)
# --------------------------------------------------------------------------- #
def get_akshare_spot(symbol: str, intraday: bool = False) -> dict:
    """轻量快照（供 realtime/watcher.py 和看板用，返回 dict 不是字符串）。

    默认用最近日线算 收盘价 + 相对前收的涨跌幅（sina，秒回，各网络都通）。
    只有 intraday=True 才去拉东财全市场实时快照(盘中有量比/换手，但很重、
    且在被墙网络会长时间卡死——所以不进默认路径)。
    Returns keys like: 名称, 最新价, 涨跌幅, 成交量, 换手率, 量比 ...
    """
    code, market = _split_symbol(symbol)
    # 1) 可选:东财全市场实时(仅在明确要盘中量比/换手时用, 且未跳过东财)
    if intraday and not _skip_eastmoney():
        try:
            spot = ak.stock_zh_a_spot_em()
            row = spot.loc[spot["代码"] == code]
            if not row.empty:
                return row.iloc[0].to_dict()
        except Exception:
            pass
    # 2) 默认:用最近日线算 收盘价 + 相对前收的涨跌幅
    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    df = _daily_normalized(code, market, start, end)
    if df is None or df.empty:
        return {"code": code, "error": "no data"}
    close = float(df.iloc[-1]["close"])
    prev = float(df.iloc[-2]["close"]) if len(df) >= 2 else close
    pct = (close / prev - 1) * 100 if prev else 0.0
    return {
        "代码": code, "名称": code, "最新价": round(close, 2),
        "涨跌幅": round(pct, 2), "成交量": df.iloc[-1].get("volume", ""),
        "换手率": "", "量比": "", "_source": "daily-fallback",
    }
