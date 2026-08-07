"""Quant Orchestrator — integration layer over TradingAgents + qlib + FinRobot.

Do NOT fork the three upstream repos. This package glues them:
    - TradingAgents = the multi-agent spine (LangGraph). Used as-is.
    - qlib          = backtest / factor validation engine (called as a tool).
    - FinRobot      = deep equity-research PDF (AutoGen, run out-of-band).
Plus the A-share data adapter (AKShare) the upstream stack lacks.

Load .env FIRST — before anything imports tradingagents.default_config, which
reads TRADINGAGENTS_*/DEEPSEEK_API_KEY env vars at its own import time. Because
every entry point imports through this package, doing it here guarantees the
ordering.
"""

import os as _os
from pathlib import Path as _Path

try:
    from dotenv import load_dotenv as _load_dotenv

    # Prefer quant_orchestrator/.env, then project-root .env.
    for _candidate in (_Path(__file__).parent / ".env", _Path(__file__).parent.parent / ".env"):
        if _candidate.exists():
            _load_dotenv(_candidate, override=False)
            break
except ImportError:
    pass  # python-dotenv is a TradingAgents dep; if absent, rely on real env vars.

__all__ = ["pipeline", "config"]
