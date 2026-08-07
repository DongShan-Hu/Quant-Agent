"""Intraday 做T engine — 秒级盘中信号循环.

架构定位：LLM 定方向/底仓（日线级，pipeline.analyze），本引擎做日内（秒级规则）。
免费 HTTP 接口轮询周期 3~5 秒——「毫秒级」散户既不可能也无必要，秒级足够做T。

信号规则（VWAP 均值回归 + 量能过滤）：
    正T（先卖后买，需底仓≥300股）:
        开仓: 现价偏离VWAP > +threshold 且 量比≥1.0 → 卖出 1/3 底仓
        平仓: 偏离回落到 +close_band 以内 → 买回同量
    反T（先买后卖，需现金）:
        开仓: 偏离 < -threshold → 买入同量
        平仓: 偏离回到 -close_band 以内 → 卖出（卖的是旧底仓）
    强制平仓: 14:50 后所有未平仓T腿按市价了结
    不开仓时段: 9:35前 / 11:30~13:00 / 14:30后（尾盘不开新T）

Usage:
    py -3.12 -m quant_orchestrator.paper.intraday            # 盘中持续循环
    py -3.12 -m quant_orchestrator.paper.intraday --once     # 扫一轮就退出（测试用）
    py -3.12 -m quant_orchestrator.paper.intraday --interval 3
"""

from __future__ import annotations

import argparse
import os
import time
from datetime import datetime

from ..adapters.tencent_spot import get_tencent_spots, intraday_vwap
from ..config import WATCHLIST
from . import ai_decision
from .account import PaperAccount
from . import store

T_THRESHOLD = float(os.getenv("QO_T_THRESHOLD_PCT", "1.2")) / 100   # 偏离VWAP触发阈值
T_CLOSE_BAND = float(os.getenv("QO_T_CLOSE_BAND_PCT", "0.3")) / 100  # 回归平仓带宽
MIN_VOL_RATIO = float(os.getenv("QO_T_MIN_VOL_RATIO", "1.0"))        # 量比过滤


def is_trading_time(now: datetime | None = None) -> bool:
    """A股盘中（含午休判断）。只做时间窗，不校验节假日。"""
    now = now or datetime.now()
    if now.isoweekday() > 5:
        return False
    hm = now.hour * 100 + now.minute
    return (935 <= hm <= 1130) or (1300 <= hm <= 1455)


def can_open_t(now: datetime | None = None) -> bool:
    """允许开新T腿的时段（尾盘14:30后不开）。"""
    now = now or datetime.now()
    hm = now.hour * 100 + now.minute
    return (935 <= hm <= 1130) or (1300 <= hm <= 1430)


class IntradayTEngine:
    def __init__(self, watchlist: list[str] | None = None):
        self.account = PaperAccount()
        self.watchlist = watchlist or WATCHLIST
        self._vwap_cache: dict[str, tuple[float, float]] = {}  # sym -> (vwap, ts)
        self._legs: dict[int, dict] = {}   # t_id -> open leg exec result

    # ------------------------------------------------------------------ #
    # data helpers
    # ------------------------------------------------------------------ #
    def vwap(self, symbol: str) -> float | None:
        """VWAP cached for 60s (1 HTTP call per symbol per minute)."""
        ts = time.time()
        cached = self._vwap_cache.get(symbol)
        if cached and ts - cached[1] < 60:
            return cached[0]
        v = intraday_vwap(symbol)
        if v:
            self._vwap_cache[symbol] = (v, ts)
        return v

    @staticmethod
    def t_shares(base_shares: int) -> int:
        """做T量 = 底仓的1/3，100股取整。不足100股不做。"""
        return (base_shares // 3) // 100 * 100

    # ------------------------------------------------------------------ #
    # core scan
    # ------------------------------------------------------------------ #
    def scan_once(self) -> list[str]:
        """One scan cycle: spots -> signals -> execute. Returns action logs."""
        logs: list[str] = []
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        now_hm = now.strftime("%H:%M:%S")

        # 1) Force-close window: 14:50+ close all open T legs at market
        force_close = now.hour * 100 + now.minute >= 1450
        allow_open = can_open_t(now)

        positions = self.account.positions
        if not positions and not store.open_t_trades():
            return logs

        symbols = list(set(positions) | {t["symbol"] for t in store.open_t_trades()})
        spots = get_tencent_spots(symbols)

        for sym in symbols:
            spot = spots.get(sym.replace("SH", "").replace("SZ", ""), spots.get(sym))
            if not spot or "error" in spot:
                continue
            price = spot["最新价"]
            vwap = self.vwap(sym)
            if not price or not vwap:
                continue
            dev = price / vwap - 1.0

            open_legs = [t for t in store.open_t_trades() if t["symbol"] == sym]

            # ---- close existing legs ----
            for leg in open_legs:
                should_close = force_close
                if leg["direction"] == "positive" and dev <= T_CLOSE_BAND:
                    should_close = True   # 正T: 价格回落到VWAP附近 → 买回
                elif leg["direction"] == "reverse" and dev >= -T_CLOSE_BAND:
                    should_close = True   # 反T: 价格回升到VWAP附近 → 卖出
                if should_close:
                    self._close_leg(leg, sym, price, now_hm, logs)

            # ---- open new legs (AI decision, not blind rules) ----
            if not open_legs and allow_open and not force_close:
                base = positions.get(sym)
                base_shares = base["shares"] if base else 0
                shares = self.t_shares(base_shares)
                vol_ratio = spot.get("量比", 0)
                triggered = abs(dev) >= T_THRESHOLD and shares >= 100 and vol_ratio >= MIN_VOL_RATIO

                if triggered and not ai_decision.in_cooldown(sym):
                    direction_hint = "sell_t" if dev > 0 else "buy_t"
                    decision = self._ask_ai(sym, spot, vwap, dev, direction_hint,
                                            positions.get(sym), now_hm, logs)
                    if decision and decision.action == "sell_t":
                        res = self.account.t_sell(f"{today} {now_hm}", sym, price, shares)
                        if res:
                            t_id = store.add_t_open(today, sym, "positive", now_hm, price, shares)
                            self._legs[t_id] = res
                            logs.append(f"{now_hm} 🤖AI正T {sym} 卖{shares}股@{res['price']} "
                                        f"[{decision.confidence}] {decision.reason}")
                    elif decision and decision.action == "buy_t":
                        res = self.account.t_buy(f"{today} {now_hm}", sym, price, shares)
                        if res:
                            t_id = store.add_t_open(today, sym, "reverse", now_hm, price, shares)
                            self._legs[t_id] = res
                            logs.append(f"{now_hm} 🤖AI反T {sym} 买{shares}股@{res['price']} "
                                        f"[{decision.confidence}] {decision.reason}")
                    elif decision:
                        logs.append(f"{now_hm} 🤖AI观望 {sym} (偏离{dev:+.1%}) {decision.reason}")

        return logs

    # ------------------------------------------------------------------ #
    # AI decision helpers
    # ------------------------------------------------------------------ #
    _regime_cache: dict = {"value": "震荡市", "ts": 0.0}

    @classmethod
    def _get_regime(cls) -> str:
        import time as _time
        if _time.time() - cls._regime_cache["ts"] > 300:
            try:
                from ..agents.market_regime import classify_regime
                r = classify_regime()
                cn = {"bull": "牛市", "bear": "熊市", "range": "震荡市", "high_vol": "高波动"}
                cls._regime_cache["value"] = cn.get(r["regime"], r["regime"])
                cls._regime_cache["ts"] = _time.time()
            except Exception:
                pass
        return cls._regime_cache["value"]

    def _minute_trend(self, sym: str) -> str:
        """Recent 5-min price trajectory as a compact string."""
        from ..adapters.tencent_spot import fetch_minute_bars
        df = fetch_minute_bars(sym, period="5")
        if df is None or len(df) < 3:
            return "数据不足"
        tail = df.tail(6)
        prices = [float(p) for p in tail["close"].tolist()]
        parts = [f"{p:.2f}" for p in prices]
        trend = "→".join(parts)
        chg = (prices[-1] / prices[0] - 1) * 100
        direction = "走强" if chg > 0.3 else ("走弱" if chg < -0.3 else "横盘")
        return f"{trend} ({direction} {chg:+.1f}%)"

    def _ask_ai(self, sym: str, spot: dict, vwap: float, dev: float,
                direction_hint: str, position: dict | None,
                now_hm: str, logs: list[str]) -> ai_decision.AIDecision | None:
        """Collect context and ask AI whether to act on this trigger."""
        name = spot.get("名称", sym)
        trend = self._minute_trend(sym)
        regime = self._get_regime()
        t_today = len([t for t in store.get_t_trades(100)
                       if t["date"] == datetime.now().strftime("%Y-%m-%d")])
        trigger = f"VWAP偏离{dev:+.1%}，量比{spot.get('量比', 0)}，触发{'正T' if direction_hint == 'sell_t' else '反T'}候选"

        decision = ai_decision.quick_decide(
            symbol=sym, name=name, spot=spot, vwap=vwap,
            minute_trend=trend, position=position,
            market_regime=regime, t_today=t_today,
            trigger_event=trigger,
        )
        logs.append(f"{now_hm} 🔍AI评估 {sym} (偏离{dev:+.1%}) → {decision.action.upper()} "
                    f"[{decision.confidence}] {decision.reason}")
        return decision if decision.action != "hold" else decision

    def _close_leg(self, leg: dict, sym: str, price: float, now_hm: str, logs: list[str]) -> None:
        t_id = leg["id"]
        shares = leg["shares"]
        open_res = self._legs.get(t_id)
        if leg["direction"] == "positive":
            res = self.account.t_buy(f"{leg['date']} {now_hm}", sym, price, shares)
            if not res:
                return
            pnl = (open_res["price"] - res["price"]) * shares - open_res["cost"] - res["cost"] if open_res else 0.0
            tag = "正T平仓(买回)"
        else:
            res = self.account.t_sell(f"{leg['date']} {now_hm}", sym, price, shares)
            if not res:
                return
            pnl = (res["price"] - open_res["price"]) * shares - open_res["cost"] - res["cost"] if open_res else 0.0
            tag = "反T平仓(卖出)"
        store.close_t(t_id, now_hm, res["price"], round(pnl, 2))
        self._legs.pop(t_id, None)
        logs.append(f"{now_hm} {tag} {sym} {shares}股@{res['price']} T盈亏 {pnl:+.0f}元")

    # ------------------------------------------------------------------ #
    # main loop
    # ------------------------------------------------------------------ #
    def run(self, interval: float = 5.0) -> None:
        print(f"[做T引擎] 启动，轮询 {interval}s，阈值 ±{T_THRESHOLD:.1%}，"
              f"回归带 ±{T_CLOSE_BAND:.1%}，Ctrl+C 停止")
        while True:
            if is_trading_time():
                try:
                    logs = self.scan_once()
                    for line in logs:
                        print(f"[做T] {line}", flush=True)
                except Exception as exc:
                    print(f"[做T] 扫描异常: {type(exc).__name__}: {exc}", flush=True)
            else:
                # 非盘中：把遗留 open 腿标记为 carried（隔夜）
                for leg in store.open_t_trades():
                    store.carry_t(leg["id"])
                    print(f"[做T] 收盘遗留腿标记 carried: {leg['symbol']} {leg['direction']}")
                time.sleep(60)
                continue
            time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description="秒级做T引擎（模拟盘）")
    parser.add_argument("--once", action="store_true", help="只扫一轮就退出")
    parser.add_argument("--interval", type=float, default=5.0, help="轮询间隔秒")
    args = parser.parse_args()

    engine = IntradayTEngine()
    if args.once:
        if not is_trading_time():
            print("当前非盘中时段（9:35-11:30 / 13:00-14:55），--once 仍会扫描一次但不强制过滤")
        logs = engine.scan_once()
        if logs:
            for line in logs:
                print(f"[做T] {line}")
        else:
            print("[做T] 本轮无信号")
            # 打印当前偏离状态供参考
            positions = engine.account.positions
            if positions:
                spots = get_tencent_spots(list(positions))
                for sym in positions:
                    s = spots.get(sym)
                    v = engine.vwap(sym)
                    if s and v:
                        dev = s["最新价"] / v - 1
                        print(f"  {s['名称']}({sym}): 现价{s['最新价']} VWAP {v:.2f} "
                              f"偏离 {dev:+.2%} 量比{s.get('量比', '-')}")
    else:
        engine.run(interval=args.interval)


if __name__ == "__main__":
    main()
