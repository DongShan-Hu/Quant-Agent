"""Symbol normalization + A-share detection (pure logic, no network)."""

import pytest

from quant_orchestrator.adapters.akshare_vendor import (
    _split_symbol,
    _to_akshare_date,
    is_ashare,
)
from quant_orchestrator.adapters.qlib_service import _to_qlib_symbol


@pytest.mark.parametrize(
    "raw, code, market",
    [
        ("600519", "600519", "sh"),          # bare -> inferred from leading 6
        ("600519.SS", "600519", "sh"),       # yfinance Shanghai suffix
        ("600519.SH", "600519", "sh"),
        ("sh600519", "600519", "sh"),        # sina convention
        ("000001", "000001", "sz"),          # leading 0 -> Shenzhen
        ("300750", "300750", "sz"),          # ChiNext -> Shenzhen
        ("000001.SZ", "000001", "sz"),
        ("sz000001", "000001", "sz"),
        ("830799", "830799", "bj"),          # Beijing exchange
        (" 600519 ", "600519", "sh"),        # whitespace tolerated
        ("600519.ss", "600519", "sh"),       # lowercase suffix
    ],
)
def test_split_symbol(raw, code, market):
    assert _split_symbol(raw) == (code, market)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("600519", True),
        ("sh600519", True),
        ("600519.SS", True),
        ("000001.SZ", True),
        ("AAPL", False),
        ("BTC-USD", False),
        ("", False),
        ("12345", False),                    # too short
    ],
)
def test_is_ashare(raw, expected):
    assert is_ashare(raw) is expected


def test_to_akshare_date():
    assert _to_akshare_date("2024-01-31") == "20240131"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("600519", "SH600519"),
        ("600519.SS", "SH600519"),
        ("000001", "SZ000001"),
        ("000001.SZ", "SZ000001"),
    ],
)
def test_to_qlib_symbol(raw, expected):
    assert _to_qlib_symbol(raw) == expected
