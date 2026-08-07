"""Unified config for the integration layer.

Builds a TradingAgents config dict pre-wired for A-share analysis, then lets you
override the LLM backend (API vs local Ollama/vLLM). Import `build_config()`
and pass the result into `TradingAgentsGraph(config=...)`.
"""

from __future__ import annotations

import os

from tradingagents.default_config import DEFAULT_CONFIG


def build_config(local_llm: bool = False) -> dict:
    """Return a TradingAgents config wired for A-share + your LLM choice.

    local_llm=False -> use whatever provider your env/.env selects (API).
    local_llm=True  -> route to an OpenAI-compatible local server (Ollama/vLLM).
                       TradingAgents talks to it via `backend_url`.
    """
    config = DEFAULT_CONFIG.copy()

    # --- A-share data routing -------------------------------------------- #
    # Point the categories that HAVE an akshare implementation at akshare.
    # (register_akshare() must have been called so these vendors exist.)
    config["data_vendors"] = {
        **config["data_vendors"],
        "core_stock_apis": "akshare",
        "fundamental_data": "akshare",
        "news_data": "akshare",
        "technical_indicators": "akshare",
        # macro_data stays on fred (or swap for an akshare macro fn later).
    }

    # A-share benchmark for the reflection/alpha layer (上证综指).
    # TA's benchmark_map already maps ".SS" -> "000001.SS"; set explicitly here
    # so bare 6-digit codes also get a sane benchmark.
    config["benchmark_ticker"] = os.getenv("QO_BENCHMARK", "000001.SS")

    # Keep debate cheap by default; raise for higher-conviction decision points.
    config["max_debate_rounds"] = int(os.getenv("QO_DEBATE_ROUNDS", "1"))
    config["max_risk_discuss_rounds"] = int(os.getenv("QO_RISK_ROUNDS", "1"))
    config["output_language"] = os.getenv("QO_OUTPUT_LANG", "Chinese")

    # --- LLM backend ----------------------------------------------------- #
    if local_llm:
        # TradingAgents has NATIVE ollama support: provider "ollama" auto-resolves
        # base_url to http://localhost:11434/v1 (override with OLLAMA_BASE_URL) and
        # needs no API key. No manual backend_url needed.
        config["llm_provider"] = "ollama"
        config["backend_url"] = None
        # Defaults sized for a typical machine; bigger = better reasoning.
        config["deep_think_llm"] = os.getenv("QO_DEEP_MODEL", "qwen2.5:14b")
        config["quick_think_llm"] = os.getenv("QO_QUICK_MODEL", "qwen2.5:7b")

    return config


# The instruments you actively watch (used by realtime/watcher.py). Edit freely.
WATCHLIST = [s.strip() for s in os.getenv("QO_WATCHLIST", "600519,000001,300750").split(",")]
