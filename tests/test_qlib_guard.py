"""qlib_service guards that don't need qlib data (init is monkeypatched out)."""


def test_v2_short_guard(monkeypatch):
    """TopkDropout(topk=1) can only buy — short must fail fast, not silently
    backtest a long (P2 fix)."""
    from quant_orchestrator.adapters import qlib_service

    monkeypatch.setattr(qlib_service, "_ensure_qlib", lambda: None)
    result = qlib_service.backtest_signal_v2("600519", direction="short")

    assert "error" in result
    assert "short" in result["error"].lower()
    assert result["direction"] == "short"


def test_v2_short_guard_normalizes_symbol(monkeypatch):
    from quant_orchestrator.adapters import qlib_service

    monkeypatch.setattr(qlib_service, "_ensure_qlib", lambda: None)
    result = qlib_service.backtest_signal_v2("600519.SS", direction="short")
    assert result["symbol"] == "SH600519"
