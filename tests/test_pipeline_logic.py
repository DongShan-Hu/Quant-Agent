"""Decision -> direction mapping + report assembly (the P0-era bug fix)."""

import pytest

from quant_orchestrator.pipeline import (
    _build_full_report,
    _decision_to_direction,
    _section,
)


@pytest.mark.parametrize(
    "decision, expected",
    [
        ("BUY", "long"),
        ("Buy and Hold", "long"),
        ("OVERWEIGHT the position", "long"),
        ("建议增持", "long"),
        ("买入", "long"),
        ("Accumulate on dips", "long"),
        ("SELL", "short"),
        ("Underweight", "short"),       # keyword anywhere, not just prefix
        ("Reduce exposure", "short"),
        ("减持", "short"),
        ("看空该股", "short"),
        ("HOLD", "hold"),
        ("Wait and see", "hold"),
        ("观望", "hold"),
        ("", "hold"),
        (None, "hold"),
    ],
)
def test_decision_to_direction(decision, expected):
    assert _decision_to_direction(decision) == expected


def test_section_skips_blank():
    assert _section("标题", "") == ""
    assert _section("标题", None) == ""
    assert _section("标题", "  ") == ""
    assert "## 标题" in _section("标题", "内容")


def test_build_full_report_contains_core_sections():
    final_state = {
        "market_report": "技术面内容",
        "investment_debate_state": {"history": "多空辩论内容"},
        "final_trade_decision": "BUY",
    }
    report = _build_full_report(
        "600519", "2026-08-06", "RANGE 震荡市", final_state,
        "BUY", "long", "# 量化验证内容",
    )
    assert "600519" in report
    assert "2026-08-06" in report
    assert "BUY" in report
    assert "技术面内容" in report
    assert "多空辩论内容" in report
    assert "量化验证内容" in report
    # missing sections are simply omitted, not rendered empty
    assert "新闻 / 舆情分析" not in report
