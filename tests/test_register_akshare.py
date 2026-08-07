"""Vendor registration + auto-discovery of load_ohlcv patch points."""

import sys
import types


def test_register_akshare_splices_routing_tables():
    from tradingagents.dataflows import interface as iface
    from quant_orchestrator.adapters.register_akshare import register_akshare

    register_akshare()

    assert "akshare" in iface.VENDOR_LIST
    for method in (
        "get_stock_data", "get_indicators", "get_fundamentals",
        "get_balance_sheet", "get_cashflow", "get_income_statement",
        "get_insider_transactions", "get_news", "get_global_news",
    ):
        assert "akshare" in iface.VENDOR_METHODS[method], method

    register_akshare()  # idempotent — must not raise or duplicate


def test_patch_autodiscovers_consumer_modules(monkeypatch):
    """A module that already bound the OLD load_ohlcv gets re-pointed,
    without hardcoding its name anywhere."""
    from tradingagents.dataflows import stockstats_utils
    from quant_orchestrator.adapters import akshare_vendor
    from quant_orchestrator.adapters.register_akshare import _patch_load_ohlcv

    # Simulate a pristine state: an unpatched source fn + one consumer module
    # that imported it by name (like market_data_validator does).
    sentinel = lambda symbol, curr_date: ("orig", symbol)  # noqa: E731
    monkeypatch.setattr(stockstats_utils, "load_ohlcv", sentinel, raising=False)

    # Mock the A-share loader BEFORE patching: patched() captures it in its
    # closure at patch time. Keeps this test fully offline.
    monkeypatch.setattr(
        akshare_vendor, "load_ashare_ohlcv", lambda s, d: ("ak", s)
    )

    fake_name = "tradingagents.dataflows._test_consumer"
    fake_mod = types.ModuleType(fake_name)
    fake_mod.load_ohlcv = sentinel
    sys.modules[fake_name] = fake_mod
    try:
        _patch_load_ohlcv()
        patched = stockstats_utils.load_ohlcv
        assert getattr(patched, "_qo_patched", False)

        # auto-discovery re-pointed the consumer without us naming it
        assert fake_mod.load_ohlcv is patched

        # routing: US symbol falls through to the original implementation
        assert patched("AAPL", "2024-01-01") == ("orig", "AAPL")

        # routing: A-share symbol goes to the akshare loader (mocked above)
        assert patched("600519", "2024-01-01") == ("ak", "600519")

        # idempotent: a second patch does not double-wrap
        _patch_load_ohlcv()
        assert stockstats_utils.load_ohlcv is patched
        assert fake_mod.load_ohlcv is patched
    finally:
        sys.modules.pop(fake_name, None)


def test_patch_does_not_touch_unrelated_functions(monkeypatch):
    """Modules whose load_ohlcv is a DIFFERENT function must be left alone."""
    from tradingagents.dataflows import stockstats_utils
    from quant_orchestrator.adapters.register_akshare import _patch_load_ohlcv

    sentinel = lambda symbol, curr_date: ("orig", symbol)  # noqa: E731
    monkeypatch.setattr(stockstats_utils, "load_ohlcv", sentinel, raising=False)

    unrelated = lambda symbol, curr_date: ("unrelated", symbol)  # noqa: E731
    fake_name = "tradingagents.dataflows._test_unrelated"
    fake_mod = types.ModuleType(fake_name)
    fake_mod.load_ohlcv = unrelated
    sys.modules[fake_name] = fake_mod
    try:
        _patch_load_ohlcv()
        assert fake_mod.load_ohlcv is unrelated
    finally:
        sys.modules.pop(fake_name, None)
