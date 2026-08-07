"""CLI: LLM-driven paper trading backfill.

Usage:
    py -3.12 -m quant_orchestrator.paper.backfill_llm --days 10 --workers 4

Resume-safe: re-running skips (date, symbol) pairs already in the DB.
NOTE: resets the paper account first unless --no-reset is passed.
"""

from __future__ import annotations

import argparse
import time

from quant_orchestrator.paper import store
from quant_orchestrator.paper.engine import PaperEngine


def main():
    parser = argparse.ArgumentParser(description="LLM-driven paper trading backfill")
    parser.add_argument("--days", type=int, default=10, help="trading days to replay (default 10)")
    parser.add_argument("--workers", type=int, default=4, help="parallel LLM calls (default 4)")
    parser.add_argument("--no-reset", action="store_true", help="keep existing paper account state")
    args = parser.parse_args()

    if not args.no_reset:
        store.reset_db()
        print("[INFO] paper account reset (fresh ¥1,000,000)")

    engine = PaperEngine()
    t0 = time.time()
    done = [0]

    def prog(day, sym, direction):
        done[0] += 1
        elapsed = time.time() - t0
        print(f"[{elapsed:7.1f}s] {day} {sym} -> {direction}", flush=True)

    print(f"=== LLM backfill: last {args.days} trading days, workers={args.workers} ===", flush=True)
    summary = engine.backfill_llm(days=args.days, workers=args.workers, progress=prog)

    print("\n=== AI 策略绩效 ===", flush=True)
    for k, v in summary.items():
        print(f"  {k}: {v}", flush=True)
    print(f"\n[DONE] total {time.time()-t0:.0f}s, {done[0]} analyses", flush=True)


if __name__ == "__main__":
    main()
