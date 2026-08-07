"""Realtime watcher — the HYBRID architecture (你选了"决策点+实时都要").

The key insight: a full TradingAgents debate is SLOW and EXPENSIVE (many LLM
calls). You cannot run it every minute. So the realtime layer is a CHEAP,
LLM-FREE loop that polls A-share snapshots and applies plain rules; only when a
rule FIRES does it trigger the expensive `pipeline.analyze()` deep dive.

    poll spot (akshare, seconds)  ─►  rule signals (no LLM)  ─►  on trigger:
                                                                 run full analyze()

Rules here are deliberately simple placeholders — tune them, or replace with
your own (突破/放量/资金流拐点/回撤止损...). During market hours only.
"""

from __future__ import annotations

import time
from datetime import datetime

from ..adapters.akshare_vendor import get_akshare_spot
from ..config import WATCHLIST
from ..log import get_logger
from ..pipeline import analyze

logger = get_logger(__name__)

# Per-symbol cooldown so one noisy stock can't spam deep analyses.
_last_fired: dict[str, float] = {}
COOLDOWN_SEC = 60 * 30


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def check_signal(symbol: str) -> tuple[bool, str]:
    """Cheap rule check on a live snapshot. Returns (fire?, reason)."""
    snap = get_akshare_spot(symbol)
    if "error" in snap:
        return False, snap["error"]

    pct = _num(snap.get("涨跌幅"))       # 涨跌幅 %
    turnover = _num(snap.get("换手率"))   # 换手率 %
    vol_ratio = _num(snap.get("量比"))    # 量比

    # Example triggers — replace with your real playbook.
    if abs(pct) >= 5.0:
        return True, f"价格异动 涨跌幅={pct:.1f}%"
    if vol_ratio >= 3.0 and turnover >= 5.0:
        return True, f"放量突破 量比={vol_ratio:.1f} 换手={turnover:.1f}%"
    return False, f"quiet (涨跌幅={pct:.1f}%, 量比={vol_ratio:.1f})"


def watch(symbols: list[str] | None = None, interval: int = 30, dry_run: bool = False):
    """Poll loop. `dry_run=True` prints triggers without running the LLM chain."""
    symbols = symbols or WATCHLIST
    logger.info("Watching %s every %ds (Ctrl+C to stop) | dry_run=%s", symbols, interval, dry_run)
    try:
        while True:
            now = time.time()
            for sym in symbols:
                fired, reason = check_signal(sym)
                stamp = datetime.now().strftime("%H:%M:%S")
                if fired and (now - _last_fired.get(sym, 0)) > COOLDOWN_SEC:
                    _last_fired[sym] = now
                    logger.warning("[%s] TRIGGER %s: %s -> deep analysis", stamp, sym, reason)
                    if not dry_run:
                        packet = analyze(sym)
                        logger.info("Analysis complete for %s", sym)
                else:
                    logger.debug("[%s] %s: %s", stamp, sym, reason)
            time.sleep(interval)
    except KeyboardInterrupt:
        logger.info("Watcher stopped by user.")


if __name__ == "__main__":
    # Safe default: dry run so you don't burn tokens while testing wiring.
    watch(dry_run=True)
