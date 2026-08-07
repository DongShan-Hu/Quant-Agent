"""Background analysis runner — keeps the dashboard UI responsive.

A full multi-agent analysis takes 1-3 minutes. Running it synchronously in the
Streamlit button handler blocks the entire UI. Instead we run it in a daemon
thread and poll its status; the page re-renders every couple of seconds showing
elapsed time, and the rest of the dashboard stays alive.

Usage (in app.py):
    run_id = start_run(symbol)          # kicks off a worker thread
    run = get_run(run_id)               # {"status": running|done|error, ...}
"""

from __future__ import annotations

import threading
import time
import uuid

from quant_orchestrator.log import get_logger

logger = get_logger(__name__)

# In-process registry of runs. Streamlit reruns the script on every interaction
# but keeps the Python process alive, so a module-level dict survives reruns.
_RUNS: dict[str, dict] = {}
_LOCK = threading.Lock()


def start_run(symbol: str, local_llm: bool = False) -> str:
    """Launch an analysis in a background thread. Returns the run id."""
    run_id = uuid.uuid4().hex[:8]
    run = {
        "id": run_id,
        "symbol": symbol,
        "status": "running",
        "packet": None,
        "error": None,
        "started": time.time(),
        "finished": None,
    }
    with _LOCK:
        _RUNS[run_id] = run

    def worker():
        try:
            from quant_orchestrator.pipeline import analyze
            logger.info("[run %s] analysis started for %s", run_id, symbol)
            packet = analyze(symbol, local_llm=local_llm)
            run["packet"] = packet
            run["status"] = "done"
            logger.info("[run %s] analysis done for %s", run_id, symbol)
        except Exception as exc:
            run["error"] = f"{type(exc).__name__}: {exc}"
            run["status"] = "error"
            logger.error("[run %s] analysis failed for %s: %s", run_id, symbol, exc)
        finally:
            run["finished"] = time.time()

    threading.Thread(target=worker, name=f"qo-analysis-{run_id}", daemon=True).start()
    return run_id


def get_run(run_id: str | None) -> dict | None:
    if not run_id:
        return None
    return _RUNS.get(run_id)


def elapsed(run: dict) -> float:
    end = run.get("finished") or time.time()
    return end - run["started"]
