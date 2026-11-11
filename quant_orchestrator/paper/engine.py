"""Paper trading engine — signals → orders → execution → settlement.

Daily cycle for trade date T (no look-ahead):
    1. Execute pending orders at T's OPEN price.
    2. Generate signals using data up to T's CLOSE.
    3. Create new pending orders (they execute at T+1 open).
    4. Settle: mark positions at T's close, snapshot equity.

Modes:
    rule — MA20 cross (free, fast, backtestable). Default.
    llm  — full pipeline.analyze() multi-agent debate per stock (costs tokens).

backfill() replays history in rule mode so you get an instant simulated
track record instead of waiting months.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

import pandas as pd

from ..adapters.akshare_vendor import _daily_normalized, _split_symbol
from ..config import WATCHLIST
from .account import PaperAccount
from . import store

DEFAULT_MAX_POSITIONS = int(os.getenv("QO_PAPER_MAX_POS", "5"))
INDEX_ETF = os.getenv("QO_INDEX_ETF", "510050")   # 指数择时底仓：上证50 ETF


class PaperEngine:
    def __init__(
        self,
        watchlist: list[str] | None = None,
        max_positions: int = DEFAULT_MAX_POSITIONS,
        initial_capital: float = 1_000_000,
    ):
        self.account = PaperAccount(initial_capital=initial_capital)
        self.watchlist = watchlist or WATCHLIST
        self.max_positions = max_positions
        self.etf_symbol = INDEX_ETF
        self._data: dict[str, pd.DataFrame] = {}   # symbol -> full history
        self._index: pd.DataFrame | None = None    # benchmark history

    # ------------------------------------------------------------------ #
    # data loading
    # ------------------------------------------------------------------ #
    def load_data(self, start: str, end: str) -> None:
        """Fetch daily bars for all watchlist symbols + benchmark index once."""
        warm_start = (datetime.strptime(start, "%Y-%m-%d") - timedelta(days=90)).strftime("%Y-%m-%d")
        for sym in self.watchlist:
            if sym == self.etf_symbol:
                continue          # ETF 走 _load_etf，不在这里用个股接口拉
            code, market = _split_symbol(sym)
            df = _daily_normalized(code, market, warm_start, end)
            if df is not None and not df.empty:
                df = df.copy()
                df["date"] = pd.to_datetime(df["date"])
                df = df.sort_values("date").reset_index(drop=True)
                self._data[sym] = df

        import akshare as ak
        try:
            # stock_zh_index_daily returns FULL history (no date params in akshare>=1.18);
            # slice locally.
            idx = ak.stock_zh_index_daily(symbol="sh000001")
            if idx is not None and not idx.empty:
                idx = idx.copy()
                idx["date"] = pd.to_datetime(idx["date"])
                idx = idx[(idx["date"] >= warm_start) & (idx["date"] <= end)]
                self._index = idx.sort_values("date").reset_index(drop=True)
        except Exception:
            self._index = None

        # 指数 ETF（index_timing 模式底仓）。个股接口不覆盖 ETF，走新浪 fund_etf。
        self._load_etf(warm_start, end)

    def _load_etf(self, start: str, end: str) -> None:
        """加载指数 ETF 日线到 self._data（新浪 fund_etf_hist_sina，东财被墙）。"""
        import akshare as ak

        code = self.etf_symbol
        market = "sh" if code.startswith("5") else "sz"
        try:
            df = ak.fund_etf_hist_sina(symbol=f"{market}{code}")
            if df is None or df.empty:
                return
            df = df.copy()
            df["date"] = pd.to_datetime(df["date"])
            df = df[(df["date"] >= start) & (df["date"] <= end)]
            df = df.sort_values("date").reset_index(drop=True)
            # 统一列名（个股 _daily_normalized 用小写 close；ETF 已有 open/high/low/close/volume）
            self._data[code] = df
        except Exception as exc:
            logger.warning("加载 ETF %s 失败: %s", code, exc)

    def trading_days(self, start: str, end: str) -> list[str]:
        if self._index is not None:
            days = self._index[
                (self._index["date"] >= start) & (self._index["date"] <= end)
            ]["date"]
            return [d.strftime("%Y-%m-%d") for d in days]
        # fallback: union of stock dates
        all_days = set()
        for df in self._data.values():
            for d in df[(df["date"] >= start) & (df["date"] <= end)]["date"]:
                all_days.add(d.strftime("%Y-%m-%d"))
        return sorted(all_days)

    # ------------------------------------------------------------------ #
    # price helpers
    # ------------------------------------------------------------------ #
    def _bar_on(self, symbol: str, date: str) -> pd.Series | None:
        df = self._data.get(symbol)
        if df is None:
            return None
        row = df[df["date"] == pd.Timestamp(date)]
        if row.empty:
            return None
        return row.iloc[0]

    def _index_close_on(self, date: str) -> float | None:
        if self._index is None:
            return None
        row = self._index[self._index["date"] == pd.Timestamp(date)]
        if row.empty:
            return None
        return float(row.iloc[0]["close"])

    # ------------------------------------------------------------------ #
    # signals
    # ------------------------------------------------------------------ #
    def rule_signal(self, symbol: str, date: str) -> tuple[str, str]:
        """MA20 cross signal using data up to `date`. Returns (direction, reason)."""
        df = self._data.get(symbol)
        if df is None:
            return "hold", "no data"
        hist = df[df["date"] <= pd.Timestamp(date)]
        if len(hist) < 21:
            return "hold", "insufficient history"
        close = hist["close"]
        ma20 = close.rolling(20).mean()
        c0, c1 = close.iloc[-1], close.iloc[-2]
        m0, m1 = ma20.iloc[-1], ma20.iloc[-2]
        if pd.isna(m0) or pd.isna(m1):
            return "hold", "ma20 not ready"
        if c1 <= m1 and c0 > m0:
            return "long", f"金叉: 收盘{c0:.2f}上穿MA20({m0:.2f})"
        if c1 >= m1 and c0 < m0:
            return "short", f"死叉: 收盘{c0:.2f}下穿MA20({m0:.2f})"
        return "hold", f"无交叉 (close={c0:.2f}, MA20={m0:.2f})"

    def timing_signal(self, symbol: str, date: str) -> tuple[str, str]:
        """KHunter 的 4 个择时策略（布林带/RSI/支撑位/海龟）投票，卖出优先。

        和 `rule_signal` 同一个口径：只用 `date` 当天及以前的数据，信号在 D+1
        开盘成交。择时层内部靠 `live=True` 保证用的是 T 日指标而不是 T-1 ——
        细节见 screener/timing.py 的模块说明。
        """
        from ..screener import timing

        df = self._data.get(symbol)
        if df is None:
            return "hold", "no data"
        hist = df[df["date"] <= pd.Timestamp(date)]
        if len(hist) < 30:
            return "hold", "insufficient history"

        position = self.account.positions.get(symbol)
        signals = timing.evaluate(hist, position=position, cash=self.account.cash,
                                  live=True)
        return timing.combine(signals)

    def index_timing_signal(self, date: str) -> tuple[str, str]:
        """海龟(唐奇安通道) + MA20 双确认趋势择时，作用于上证指数。

        趋势跟随（已验证为正，见 research/timing_scan.py / timing_backtest.py）：
          - 站上 MA20 且未跌破海龟下沿 → long（买入 ETF）
          - 失守 MA20 或 跌破前10日低点 → short（卖出 ETF）
          - 其余 → hold（维持现状）

        只用 `date` 当天及以前的数据，信号 D+1 开盘成交（和 rule_signal 同口径）。
        """
        idx = self._index
        if idx is None:
            return "hold", "无指数数据"
        hist = idx[idx["date"] <= pd.Timestamp(date)]
        if len(hist) < 25:
            return "hold", "历史不足"
        close = hist["close"]
        c0 = float(close.iloc[-1])
        ma20 = float(close.rolling(20).mean().iloc[-1])
        chan_up = float(close.rolling(20).max().shift(1).iloc[-1])   # 前20日最高收盘（不含当日）
        chan_dn = float(close.rolling(10).min().shift(1).iloc[-1])   # 前10日最低收盘（不含当日）

        if c0 > ma20 and c0 > chan_dn:
            extra = f"，且突破前20日高{chan_up:.0f}" if c0 > chan_up else ""
            return "long", f"海龟+MA20看多: 收盘{c0:.0f}站上MA20({ma20:.0f}){extra}"
        if c0 < ma20 or c0 < chan_dn:
            return "short", f"趋势转弱: 收盘{c0:.0f}失守MA20({ma20:.0f})或跌破10日低{chan_dn:.0f}"
        return "hold", f"维持观望: 收盘{c0:.0f}"

    def llm_signal(self, symbol: str, date: str,
                   analysts: tuple[str, ...] = ("market", "news", "fundamentals")) -> tuple[str, str]:
        """Full multi-agent analysis. Slow (1~3 min/stock), costs LLM tokens.

        analysts=("market",) is the fast/cheap variant (technical only, works
        even when eastmoney is blocked); the full tuple adds news+fundamentals.
        """
        from ..pipeline import analyze

        packet = analyze(symbol, trade_date=date, selected_analysts=analysts)
        direction = packet.get("direction", "hold")
        decision = str(packet.get("decision", ""))[:200]
        return direction, decision

    def generate_signals(self, date: str, mode: str = "rule") -> list[dict]:
        """Generate signals for the whole watchlist on `date`, persist them,
        and convert to pending orders. Returns the signal list.

        mode: "rule"   MA20 金叉/死叉（快、免费）
              "timing" KHunter 4 个择时策略投票（快、免费，卖出优先）
              "llm"    完整多智能体辩论（1~3 分钟/只，烧 token）
              "index_timing" 海龟+MA20 趋势择时，底仓换指数 ETF（快、免费）
        """
        signals = []
        if mode == "index_timing":
            sym = self.etf_symbol
            try:
                direction, reason = self.index_timing_signal(date)
            except Exception as exc:
                direction, reason = "hold", f"signal error: {type(exc).__name__}"
            store.add_signal(date, sym, reason, direction, mode)
            signals.append({"symbol": sym, "direction": direction, "reason": reason})
            held = sym in self.account.positions
            has_pending = any(o["symbol"] == sym for o in store.pending_orders())
            if not has_pending:
                if direction == "long" and not held:
                    store.add_order(date, sym, "BUY")
                elif direction == "short" and held:
                    store.add_order(date, sym, "SELL")
            return signals

        for sym in self.watchlist:
            if sym not in self._data and mode in ("rule", "timing"):
                continue
            try:
                if mode == "llm":
                    direction, reason = self.llm_signal(sym, date)
                elif mode == "timing":
                    direction, reason = self.timing_signal(sym, date)
                else:
                    direction, reason = self.rule_signal(sym, date)
            except Exception as exc:
                direction, reason = "hold", f"signal error: {type(exc).__name__}"
            store.add_signal(date, sym, reason, direction, mode)
            signals.append({"symbol": sym, "direction": direction, "reason": reason})

            held = sym in self.account.positions
            has_pending = any(o["symbol"] == sym for o in store.pending_orders())
            if has_pending:
                continue
            if direction == "long" and not held and len(self.account.positions) < self.max_positions:
                store.add_order(date, sym, "BUY")
            elif direction == "short" and held:
                store.add_order(date, sym, "SELL")
        return signals

    # ------------------------------------------------------------------ #
    # execution + settlement
    # ------------------------------------------------------------------ #
    def execute_pending(self, date: str) -> list[dict]:
        """Fill pending orders at `date`'s open price."""
        filled = []
        for order in store.pending_orders():
            sym = order["symbol"]
            bar = self._bar_on(sym, date)
            if bar is None:
                continue  # suspended / no data; stays pending
            open_px = float(bar["open"])
            if open_px <= 0:
                continue
            if order["side"] == "BUY":
                price_map = self._close_map(date)
                equity = self.account.total_equity(price_map)
                if sym == self.etf_symbol:
                    target_value = equity          # 指数 ETF 择时：满仓进出
                else:
                    target_value = equity / self.max_positions
                res = self.account.buy(date, sym, open_px, target_value)
            else:
                res = self.account.sell(date, sym, open_px)
            if res:
                store.fill_order(order["id"], date, res["shares"], res["price"], res["amount"], res["cost"])
                filled.append(res)
            else:
                store.cancel_order(order["id"])
        return filled

    def _close_map(self, date: str) -> dict[str, float]:
        """Close prices of held symbols on `date` (fallback: last known close)."""
        out = {}
        for sym in self.account.positions:
            df = self._data.get(sym)
            if df is None:
                continue
            hist = df[df["date"] <= pd.Timestamp(date)]
            if not hist.empty:
                out[sym] = float(hist.iloc[-1]["close"])
        return out

    def settle(self, date: str) -> dict:
        price_map = self._close_map(date)
        idx_close = self._index_close_on(date)
        benchmark = None
        if idx_close:
            base = store.get_meta("benchmark_base")
            if base is None:
                store.set_meta("benchmark_base", f"{idx_close}")
                base = f"{idx_close}"
            benchmark = idx_close / float(base)
        return self.account.settle(date, price_map, benchmark)

    # ------------------------------------------------------------------ #
    # daily job & backfill
    # ------------------------------------------------------------------ #
    def daily(self, date: str | None = None, mode: str = "rule") -> dict:
        """One full daily cycle for `date` (default today)."""
        date = date or datetime.now().strftime("%Y-%m-%d")
        if not self._data:
            warm = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=150)).strftime("%Y-%m-%d")
            self.load_data(warm, date)
        filled = self.execute_pending(date)
        signals = self.generate_signals(date, mode=mode)
        snapshot = self.settle(date)
        return {"date": date, "filled": filled, "signals": signals, "snapshot": snapshot}

    def backfill(self, days: int = 120, mode: str = "rule", progress=None) -> dict:
        """Replay the last `days` trading days in `mode`. Builds an instant
        simulated track record. Returns summary dict."""
        end = datetime.now().strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=int(days * 1.6))).strftime("%Y-%m-%d")
        self.load_data(start, end)
        cal = self.trading_days(start, end)
        # skip warm-up: first 25 trading days only settle (no signals)
        for i, day in enumerate(cal):
            if i >= 25:
                self.execute_pending(day)
                self.generate_signals(day, mode=mode)
            self.settle(day)
            if progress:
                progress(i + 1, len(cal), day)
        return performance_summary()

    # ------------------------------------------------------------------ #
    # LLM-driven backfill — 多智能体辩论驱动模拟盘
    # ------------------------------------------------------------------ #
    def _signals_to_orders(self, date: str, sig_map: dict[str, str]) -> None:
        """Convert {symbol: direction} into pending orders (shared rules)."""
        for sym, direction in sig_map.items():
            held = sym in self.account.positions
            has_pending = any(o["symbol"] == sym for o in store.pending_orders())
            if has_pending:
                continue
            if direction == "long" and not held and len(self.account.positions) < self.max_positions:
                store.add_order(date, sym, "BUY")
            elif direction == "short" and held:
                store.add_order(date, sym, "SELL")

    def backfill_llm(self, days: int = 20, workers: int = 4, progress=None,
                     analysts: tuple[str, ...] = ("market",)) -> dict:
        """Replay the last `days` trading days driven by LLM multi-agent debates.

        For each day: execute pending orders at open → run pipeline.analyze()
        for each watchlist stock (parallel across stocks) → convert AI decisions
        to orders → settle at close.

        - Resume-safe: (date, symbol, 'llm') signals already in the DB are
          skipped, so a crashed run can be restarted without re-paying for
          completed analyses.
        - Cost: each analyze() is several DeepSeek calls. days=20 × 6 stocks
          ≈ 120 analyses ≈ tens of minutes (parallel) and a few yuan.
        - analysts defaults to ("market",) — technical-only, ~1 min/analysis,
          works when eastmoney is blocked. Pass the full tuple for richer
          (slower) debates.

        progress(day, symbol, direction) is called after each analysis.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        end = datetime.now().strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=int(days * 1.8))).strftime("%Y-%m-%d")
        self.load_data(start, end)
        cal = self.trading_days(start, end)[-days:]

        for day in cal:
            self.execute_pending(day)

            todo = [s for s in self.watchlist if not store.signal_exists(day, s, "llm")]
            sig_map: dict[str, str] = {}
            if todo:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futs = {pool.submit(self.llm_signal, sym, day, analysts): sym for sym in todo}
                    for fut in as_completed(futs):
                        sym = futs[fut]
                        try:
                            direction, reason = fut.result()
                        except Exception as exc:
                            direction, reason = "hold", f"llm error: {type(exc).__name__}"
                        store.add_signal(day, sym, reason, direction, "llm")
                        sig_map[sym] = direction
                        if progress:
                            progress(day, sym, direction)
            else:
                # all signals existed (resume) — reload directions for order conversion
                for sym in self.watchlist:
                    row = store.get_signal(day, sym, "llm")
                    if row:
                        sig_map[sym] = row["direction"]

            self._signals_to_orders(day, sig_map)
            self.settle(day)

        return performance_summary()


# ------------------------------------------------------------------ #
# performance summary (for dashboard)
# ------------------------------------------------------------------ #
def performance_summary() -> dict:
    snaps = store.get_snapshots()
    if len(snaps) < 2:
        return {"n_days": len(snaps)}

    import numpy as np

    eq = pd.Series([s["total_equity"] for s in snaps],
                   index=[s["date"] for s in snaps], dtype=float)
    bench = pd.Series([s["benchmark"] for s in snaps if s["benchmark"] is not None],
                      index=[s["date"] for s in snaps if s["benchmark"] is not None], dtype=float)

    initial = float(store.get_meta("initial_capital", "1000000"))
    total_ret = float(eq.iloc[-1] / initial - 1)
    n_days = len(eq)
    ann_ret = (1 + total_ret) ** (252 / max(n_days, 1)) - 1
    daily_ret = eq.pct_change().dropna()
    sharpe = float(daily_ret.mean() / (daily_ret.std() + 1e-9) * np.sqrt(252)) if len(daily_ret) > 1 else 0.0
    max_dd = float((eq / eq.cummax() - 1).min())

    bench_ret = float(bench.iloc[-1] - 1) if len(bench) > 1 else None

    trades = store.get_trades(limit=10000)
    sells = [t for t in trades if t["side"] == "SELL" and t["pnl"] is not None]
    win_rate = float(sum(1 for t in sells if t["pnl"] > 0) / len(sells)) if sells else None
    total_pnl = float(sum(t["pnl"] for t in sells)) if sells else 0.0

    return {
        "n_days": n_days,
        "total_return": round(total_ret, 4),
        "annual_return": round(ann_ret, 4),
        "sharpe": round(sharpe, 3),
        "max_drawdown": round(max_dd, 4),
        "benchmark_return": round(bench_ret, 4) if bench_ret is not None else None,
        "win_rate": round(win_rate, 3) if win_rate is not None else None,
        "closed_trades": len(sells),
        "total_pnl": round(total_pnl, 2),
        "current_equity": round(float(eq.iloc[-1]), 2),
        "initial_capital": initial,
    }
