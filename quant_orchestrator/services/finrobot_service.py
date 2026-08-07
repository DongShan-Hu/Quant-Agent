"""FinRobot deep-research service — OFFLINE / ASYNC, not in the LangGraph flow.

WHY separate: FinRobot is built on **AutoGen**, a different multi-agent runtime
than TradingAgents' **LangGraph**. Do NOT try to run FinRobot agents as nodes
inside the trading graph — the event loops and message models don't compose.

Instead treat FinRobot as a "deep dive" tool the analyst can request: it spins
up its own AutoGen group chat (Expert_Investor role) and produces a polished
equity research PDF (it ships reportlab charting), which you attach to the final
decision packet for the human. Run it out-of-band (a button in the dashboard, a
queue job), then reference the PDF path in the pipeline output.

Setup: see FinRobot/README + configs/ (needs OAI_CONFIG_LIST or local endpoint,
and data keys like FMP/SEC/Finnhub for US names; for A-share, FinRobot's SEC/US
sources won't apply — use it mainly for global names or swap its data funcs).
"""

from __future__ import annotations

import os
from pathlib import Path

REPORT_DIR = Path(os.getenv("QO_REPORT_DIR", "./reports"))
REPORT_DIR.mkdir(parents=True, exist_ok=True)


def generate_equity_report(ticker: str, competitor: str | None = None) -> str:
    """Kick off FinRobot's Expert_Investor to write a PDF equity research report.

    Returns the path to the generated PDF (or a message if not configured).
    This mirrors FinRobot/tutorials_advanced 'agent_annual_report'.
    """
    try:
        import autogen
        from finrobot.agents.workflow import SingleAssistantShadow
        from finrobot.utils import register_keys_from_json
    except ImportError as exc:
        return (
            f"[FinRobot not runnable: {exc}] Install FinRobot deps and configure "
            "OAI_CONFIG_LIST + data keys. See FinRobot/README.md."
        )

    # LLM config for AutoGen (separate from TradingAgents' LLM client).
    config_path = os.getenv("OAI_CONFIG_LIST", "FinRobot/OAI_CONFIG_LIST")
    llm_config = {
        "config_list": autogen.config_list_from_json(
            config_path, filter_dict={"model": [os.getenv("QO_FINROBOT_MODEL", "gpt-4o")]}
        ),
        "timeout": 120,
        "temperature": 0.5,
    }
    # Data provider keys (Finnhub/FMP/SEC ...) if present.
    keys = os.getenv("FINROBOT_KEYS", "FinRobot/config_api_keys")
    if os.path.exists(keys):
        register_keys_from_json(keys)

    work_dir = REPORT_DIR / ticker
    work_dir.mkdir(exist_ok=True)

    assistant = SingleAssistantShadow(
        "Expert_Investor",
        llm_config,
        max_consecutive_auto_reply=None,
        human_input_mode="NEVER",
    )
    task = (
        f"Write an equity research report for {ticker}"
        + (f" versus {competitor}" if competitor else "")
        + f". Save the PDF into {work_dir}. Reply TERMINATE when the PDF exists."
    )
    assistant.chat(task, use_cache=True, max_turns=50)

    pdfs = list(work_dir.glob("*.pdf"))
    return str(pdfs[0]) if pdfs else f"[FinRobot ran but no PDF found in {work_dir}]"
