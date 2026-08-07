"""Quant Validator Agent — 历史回测 / 因子检验.

Sits in your diagram BETWEEN the Bull/Bear debate and the Risk Manager. It
takes the debate's qualitative call (long/short conviction) and asks qlib:
"does this hold up empirically?" — then returns a verdict string that the Risk
Manager and Portfolio Manager must weigh.

This is the guardrail that keeps the LLM debate honest.

v2 backtest (qlib proper) is primary; v1 (quick non-overlapping) is fallback.
"""

from __future__ import annotations

from ..adapters import qlib_service


def validate(symbol: str, direction: str = "long") -> dict:
    """Run backtest (v2 + v1) + factor IC for the proposed trade.

    Returns a dict with:
        - backtest_v2: qlib proper backtest (TopkDropout + risk_analysis)
        - backtest_v1: quick non-overlapping event backtest
        - factor_ic: factor information coefficient
    """
    # v2: proper qlib backtest (primary)
    bt2 = qlib_service.backtest_signal_v2(symbol, direction=direction)
    # v1: quick sanity check (fallback / cross-check)
    bt1 = qlib_service.backtest_signal(symbol, direction=direction)
    ic = qlib_service.factor_ic(symbol)
    return {"backtest_v2": bt2, "backtest_v1": bt1, "factor_ic": ic}


def validation_report(symbol: str, direction: str = "long") -> str:
    """Formatted string for injection after the debate, before risk management."""
    res = validate(symbol, direction)
    bt2, bt1, ic = res["backtest_v2"], res["backtest_v1"], res["factor_ic"]

    lines = [f"# Quant Validation for {symbol} (proposed: {direction})"]

    # v2 (primary) — qlib proper backtest
    if "error" in bt2:
        lines.append(f"# Backtest v2 (qlib): UNAVAILABLE ({bt2['error']})")
    else:
        bench_str = f", bench={bt2.get('bench_cum_return', 'N/A')}" if bt2.get("bench_cum_return") is not None else ""
        lines.append(
            f"# Backtest v2 (qlib TopkDropout): ann_return={bt2['annual_return']:.1%}, "
            f"sharpe={bt2['sharpe']}, maxDD={bt2['max_drawdown']:.1%}, "
            f"win_rate={bt2['win_rate']:.0%}, days={bt2['trading_days']}{bench_str}"
        )

    # v1 (cross-check) — quick non-overlapping
    if "error" in bt1:
        lines.append(f"# Backtest v1 (quick): UNAVAILABLE ({bt1['error']})")
    else:
        lines.append(
            f"# Backtest v1 (non-overlap): cum_ret={bt1['cum_return']:.1%}, "
            f"ann_ret={bt1['annual_return']:.1%}, sharpe={bt1['sharpe']}, "
            f"maxDD={bt1['max_drawdown']:.1%}, win_rate={bt1['win_rate']:.0%}, "
            f"trades={bt1['trades']}"
        )

    # Factor IC
    if "error" in ic:
        lines.append(f"# Factor IC: UNAVAILABLE ({ic['error']}).")
    else:
        lines.append(
            f"# Factor IC: mean={ic['ic_mean']}, verdict={ic['verdict']}"
        )

    # Overall verdict — key off v2 if available, else v1
    primary = bt2 if "error" not in bt2 else bt1
    if "error" not in primary:
        ok = primary.get("sharpe", 0) > 0.5 and primary.get("win_rate", 0) > 0.5
        lines.append(
            f"# VALIDATION: {'SUPPORTS' if ok else 'DOES NOT CLEARLY SUPPORT'} the {direction} thesis."
        )
    else:
        lines.append(f"# VALIDATION: INCONCLUSIVE — treat thesis as unverified.")
    return "\n".join(lines) + "\n"
