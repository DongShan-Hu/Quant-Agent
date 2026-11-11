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


# --------------------------------------------------------------------------- #
# 全市场选股（同样是长任务：5000 只 × 16 策略 ≈ 3~6 分钟）
# --------------------------------------------------------------------------- #
def start_scan(top_n: int = 20, as_of: str | None = None,
               strategies: list[str] | None = None,
               min_strategies: int = 1,
               min_turnover: float = 3e7,
               with_score: bool = False,
               with_timing: bool = False) -> str:
    """后台跑一轮选股漏斗。返回 run id，用 get_run() 轮询。

    扫描本身开的是**进程池**，而这里起的是线程 —— 线程只负责等，
    GIL 不会拖慢子进程里的 pandas 计算。
    """
    run_id = uuid.uuid4().hex[:8]
    run = {
        "id": run_id,
        "symbol": f"全市场扫描({as_of or '最新'})",
        "status": "running",
        "packet": None,
        "error": None,
        "started": time.time(),
        "finished": None,
        "progress": (0, 0, 0),      # (已扫, 总数, 命中数)
        "stage": "扫描中",
    }
    with _LOCK:
        _RUNS[run_id] = run

    def worker():
        def _tick(done, total, hits):
            run["progress"] = (done, total, hits)

        try:
            from quant_orchestrator.screener import funnel
            logger.info("[run %s] 全市场扫描开始", run_id)
            df = funnel.run(top_n=top_n, as_of=as_of, strategies=strategies,
                            min_strategies=min_strategies, min_turnover=min_turnover,
                            with_score=with_score, progress=_tick)
            run["stage"] = "评分/择时中" if (with_score or with_timing) else "整理结果"
            if with_timing and not df.empty:
                df = funnel.with_timing(df, as_of=as_of)
            run["packet"] = df
            run["status"] = "done"
            logger.info("[run %s] 扫描完成，%d 只候选", run_id, len(df))
        except Exception as exc:
            run["error"] = f"{type(exc).__name__}: {exc}"
            run["status"] = "error"
            logger.error("[run %s] 扫描失败: %s", run_id, exc)
        finally:
            run["finished"] = time.time()

    threading.Thread(target=worker, name=f"qo-scan-{run_id}", daemon=True).start()
    return run_id
