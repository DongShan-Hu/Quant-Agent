"""One full 决策点分析 (decision-point analysis) run.

Wires the three repos into your architecture diagram, top to bottom:

    Market Regime (this layer)      ─ regime_report()
        ↓
    TradingAgents graph             ─ analysts → Bull/Bear debate → risk → PM
        ↓                             (news/fundamental/technical, A-share data
                                       via the akshare vendor we registered)
    Quant Validator (this layer)    ─ qlib backtest / factor IC on the call
        ↓
    Decision packet for the HUMAN   ─ no auto-trading; you decide.

Usage:
    from quant_orchestrator.pipeline import analyze
    packet = analyze("600519", "2026-07-13")
    print(packet["report"])
"""

from __future__ import annotations

import os
from datetime import date

from .adapters.register_akshare import register_akshare
from .agents.market_regime import regime_report
from .agents.quant_validator import validation_report
from .config import build_config
from .log import get_logger

logger = get_logger(__name__)

# Graph instances are expensive to build (2 LLM clients + tool nodes + compiled
# LangGraph). propagate() starts each run from a fresh initial state, so an
# instance is safe to reuse across analyze() calls. Cache per configuration.
_GRAPH_CACHE: dict[tuple, object] = {}


def _get_graph(local_llm: bool, selected_analysts: tuple[str, ...]):
    """Return a (cached) TradingAgentsGraph for this configuration."""
    key = (local_llm, tuple(selected_analysts))
    ta = _GRAPH_CACHE.get(key)
    if ta is None:
        from tradingagents.graph.trading_graph import TradingAgentsGraph

        config = build_config(local_llm=local_llm)
        logger.info("Building TradingAgentsGraph %s (cached for reuse)...", key)
        ta = TradingAgentsGraph(
            selected_analysts=list(selected_analysts), debug=False, config=config
        )
        _GRAPH_CACHE[key] = ta
    return ta


def analyze(
    symbol: str,
    trade_date: str | None = None,
    local_llm: bool = False,
    selected_analysts: tuple[str, ...] = ("market", "news", "fundamentals"),
) -> dict:
    """Run the full chain for one A-share symbol on one date.

    Returns a dict with the regime, TradingAgents decision, quant validation,
    and a combined human-readable report. Does NOT place any trade.

    selected_analysts: which analyst reports to gather before the Bull/Bear
        debate. Use ("market",) for a fast/cheap run on price+technical data
        only (handy when fundamentals/news sources are unavailable).
    """
    trade_date = trade_date or date.today().isoformat()

    # 0) Make A-share data available to TradingAgents (idempotent).
    register_akshare()

    # 1) Market regime — sets the context every downstream agent reasons within.
    regime = regime_report()

    # 2) Run the TradingAgents multi-agent graph (the bulk of your diagram).
    #    The graph instance is cached — building it costs ~2 LLM clients +
    #    tool nodes + graph compilation, and propagate() is stateless per run.
    ta = _get_graph(local_llm, tuple(selected_analysts))
    final_state, decision = ta.propagate(symbol, trade_date, asset_type="stock")

    # 3) Derive a direction from the decision and validate it with qlib.
    #    HOLD has no directional thesis to backtest — don't force it into a
    #    nonsensical short. Match keywords ANYWHERE (not just prefix) so
    #    "Underweight"/"Reduce"/"减持" map to short, "Overweight"/"Add" to long.
    direction = _decision_to_direction(decision)
    if direction == "hold":
        validation = "# 量化验证：决策为观望(Hold)，无明确方向性论点，跳过方向回测。\n"
    else:
        try:
            validation = validation_report(symbol, direction)
        except Exception as exc:  # qlib data may not be downloaded yet
            validation = f"# Quant Validation: SKIPPED ({exc}). Run qlib get_data first.\n"

    # 4) Assemble a FULL, human-readable report (all analyst reports + the
    #    bull/bear debate — not just the one-line decision) and save it as .md.
    report = _build_full_report(symbol, trade_date, regime, final_state, decision, direction, validation)
    report_path = _save_report(symbol, trade_date, report)

    return {
        "symbol": symbol,
        "date": trade_date,
        "regime": regime,
        "decision": decision,
        "direction": direction,
        "validation": validation,
        "final_state": final_state,
        "report": report,
        "report_path": report_path,
    }


def _decision_to_direction(decision) -> str:
    """Map a free-text decision to long / short / hold (keywords anywhere)."""
    d = str(decision).upper()
    long_kw = ("BUY", "LONG", "OVERWEIGHT", "ACCUMULATE", "ADD", "增持", "买入", "看多")
    short_kw = ("SELL", "SHORT", "UNDERWEIGHT", "REDUCE", "TRIM", "减持", "卖出", "看空")
    if any(k in d for k in long_kw):
        return "long"
    if any(k in d for k in short_kw):
        return "short"
    return "hold"


def _section(title: str, text) -> str:
    if not text or not str(text).strip():
        return ""
    return f"\n## {title}\n\n{str(text).strip()}\n"


def _build_full_report(symbol, trade_date, regime, final_state, decision, direction, validation) -> str:
    """Pull every rich section out of the graph's final state into one markdown doc."""
    fs = final_state if isinstance(final_state, dict) else {}
    deb = fs.get("investment_debate_state", {}) or {}
    risk = fs.get("risk_debate_state", {}) or {}

    parts = [
        f"# 决策点分析报告 · {symbol} · {trade_date}\n",
        f"> **最终决策：{decision}**（方向判定：{direction}）· 本系统不自动下单，请人工最终决策\n",
        "\n## 市场状态\n\n" + regime.strip() + "\n",
        _section("① 技术面分析", fs.get("market_report")),
        _section("② 新闻 / 舆情分析", fs.get("news_report")),
        _section("③ 基本面分析", fs.get("fundamentals_report")),
        _section("④ 多空辩论（完整对话）", deb.get("history")),
        _section("⑤ 研究经理裁决", deb.get("judge_decision") or fs.get("investment_plan")),
        _section("⑥ 交易员计划", fs.get("trader_investment_decision")),
        _section("⑦ 风控裁决", risk.get("judge_decision")),
        _section("⑧ 最终决策", fs.get("final_trade_decision") or decision),
        _section("⑨ 量化验证（qlib）", validation),
    ]
    return "".join(parts)


def _save_report(symbol, trade_date, report_md) -> str:
    """Write the markdown report to QO_REPORT_DIR and return the path."""
    from pathlib import Path

    out_dir = Path(os.getenv("QO_REPORT_DIR", "./reports"))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{symbol}_{trade_date}.md"
    path.write_text(report_md, encoding="utf-8")
    return str(path.resolve())


if __name__ == "__main__":  # quick manual test
    import sys

    sym = sys.argv[1] if len(sys.argv) > 1 else "600519"
    logger.info("Running full analysis for %s ...", sym)
    out = analyze(sym)
    print(out["report"])
    logger.info("Report saved: %s", out["report_path"])
