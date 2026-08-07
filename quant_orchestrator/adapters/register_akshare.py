"""Register the AKShare vendor into TradingAgents WITHOUT editing the repo.

TradingAgents routes every data call through two module-level tables in
`tradingagents/dataflows/interface.py`:
    VENDOR_LIST      - list of known vendor names
    VENDOR_METHODS   - {method_name: {vendor_name: impl_fn}}

We append 'akshare' entries at import time (monkeypatch). Call
`register_akshare()` ONCE, early, before building the trading graph. Then point
the config's `data_vendors` at "akshare" (see quant_orchestrator/config.py).

Keeping this as a patch (not a fork) means TradingAgents can be upgraded in
place; if the upstream table shape changes, only this file breaks — loudly.
"""

from __future__ import annotations

import sys

from tradingagents.dataflows import interface as _iface

from ..log import get_logger
from .akshare_vendor import (
    get_akshare_balance_sheet,
    get_akshare_cashflow,
    get_akshare_fundamentals,
    get_akshare_global_news,
    get_akshare_income_statement,
    get_akshare_indicator,
    get_akshare_insider_transactions,
    get_akshare_news,
    get_akshare_stock,
)

_REGISTERED = False

logger = get_logger(__name__)


def register_akshare() -> None:
    """Idempotently splice AKShare into TradingAgents' vendor routing tables."""
    global _REGISTERED
    if _REGISTERED:
        return

    if "akshare" not in _iface.VENDOR_LIST:
        _iface.VENDOR_LIST.append("akshare")

    # Map each existing method to its AKShare implementation. Only methods with
    # an A-share equivalent are added; the router already handles "vendor not
    # configured for this method" by falling through the configured chain.
    additions = {
        "get_stock_data": get_akshare_stock,
        # A-share indicators: load OHLCV from akshare (not yfinance, which can't
        # serve bare CN codes) then run stockstats.
        "get_indicators": get_akshare_indicator,
        # fundamental_data category — ALL methods must be registered because
        # config points the whole category at akshare; an unregistered method
        # would make the router raise ("vendor not available for ...").
        "get_fundamentals": get_akshare_fundamentals,
        "get_balance_sheet": get_akshare_balance_sheet,
        "get_cashflow": get_akshare_cashflow,
        "get_income_statement": get_akshare_income_statement,
        "get_insider_transactions": get_akshare_insider_transactions,
        # news_data category — both methods.
        "get_news": get_akshare_news,
        "get_global_news": get_akshare_global_news,
    }
    for method, fn in additions.items():
        table = _iface.VENDOR_METHODS.setdefault(method, {})
        table["akshare"] = fn

    _patch_load_ohlcv()
    _REGISTERED = True


def _patch_load_ohlcv() -> None:
    """Route the hardcoded-yfinance `load_ohlcv` to akshare for A-share symbols.

    market_data_validator + stockstats_utils call load_ohlcv directly (not via
    the vendor router), and it only knows Yahoo. We wrap it so CN codes go to
    akshare and everything else keeps its original behaviour.

    Patch-point discovery: every module that did `from ...stockstats_utils
    import load_ohlcv` keeps its OWN bound copy, so patching the source module
    alone is not enough. Instead of hardcoding the consumer list (which breaks
    silently when TradingAgents is upgraded), we auto-discover them: any
    already-imported `tradingagents.*` module holding the original (or a
    previously patched) load_ohlcv gets re-pointed. Modules imported LATER
    bind from the already-patched source module automatically.
    """
    from tradingagents.dataflows import stockstats_utils
    from .akshare_vendor import is_ashare, load_ashare_ohlcv

    current = getattr(stockstats_utils, "load_ohlcv", None)
    if current is not None and getattr(current, "_qo_patched", False):
        return  # already patched — idempotent

    original = current

    def patched(symbol, curr_date):
        if is_ashare(symbol):
            return load_ashare_ohlcv(symbol, curr_date)
        return original(symbol, curr_date)

    patched._qo_patched = True          # marker for idempotence/discovery
    patched.__wrapped__ = original
    patched.__name__ = "load_ohlcv"

    stockstats_utils.load_ohlcv = patched

    # Auto-discover every already-imported tradingagents module that still
    # holds an old bound copy, and re-point it.
    repointed = []
    for mod_name, mod in list(sys.modules.items()):
        if not mod_name.startswith("tradingagents") or mod is stockstats_utils:
            continue
        fn = getattr(mod, "load_ohlcv", None)
        if fn is None or fn is patched:
            continue
        if fn is original or getattr(fn, "_qo_patched", False):
            mod.load_ohlcv = patched
            repointed.append(mod_name)
    if repointed:
        logger.info("load_ohlcv patched in: %s", ", ".join(sorted(repointed)))


__all__ = ["register_akshare"]
