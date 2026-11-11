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
    止损平仓: 价格反向走 stop_pct 就认赔了结，不等尾盘
    强制平仓: 14:50 后所有未平仓T腿按市价了结
    不开仓时段: 9:35前 / 11:30~13:00 / 14:30后（尾盘不开新T）

⚠️ 这些阈值是经验值，尚未经过分钟级历史回放验证。往返摩擦约 0.30%
   （见 fees.breakeven_move_pct），目标利润必须显著高于它。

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
from ..log import get_logger
from . import ai_decision, fees
from .account import PaperAccount
from . import store

logger = get_logger(__name__)

T_THRESHOLD = float(os.getenv("QO_T_THRESHOLD_PCT", "1.2")) / 100   # 偏离VWAP触发阈值
T_CLOSE_BAND = float(os.getenv("QO_T_CLOSE_BAND_PCT", "0.3")) / 100  # 回归平仓带宽
T_STOP_PCT = float(os.getenv("QO_T_STOP_PCT", "1.0")) / 100          # T腿反向止损
MIN_VOL_RATIO = float(os.getenv("QO_T_MIN_VOL_RATIO", "1.0"))        # 量比过滤
# 扣掉往返摩擦后至少要剩这么多净利空间，否则这笔T「赢了也不赚钱」，不如不做。
MIN_EDGE = float(os.getenv("QO_T_MIN_EDGE_PCT", "0.3")) / 100


# 同一标的平仓后至少隔这么久才允许再开，止损过的当天直接不再碰。
REENTRY_COOLDOWN_MIN = int(os.getenv("QO_T_REENTRY_MIN", "30"))
NO_REENTRY_AFTER_STOP = os.getenv("QO_T_NO_REENTRY_AFTER_STOP", "1") != "0"


def reentry_block(symbol: str, date: str, now: datetime) -> str | None:
    """该不该拦住这只票的新开仓？返回原因，None = 放行。

    从**库里**读当日已平的腿，不用内存 —— `ai_decision._cooldown` 是模块级字典，
    进程一重启就清空。实测出现过：13:06:30 止损平仓，13:06:43 原地又开一笔，
    每个来回白送约 0.5% 成本。
    """
    same = [t for t in store.get_t_trades(200)
            if t["symbol"] == symbol and t["date"] == date and t["close_time"]]
    if not same:
        return None
    last = max(same, key=lambda t: t["close_time"])

    if NO_REENTRY_AFTER_STOP and (last.get("pnl") or 0) < 0:
        return f"当日已在此票亏损平仓({last['pnl']:+.0f}元)，不再重入"

    try:
        closed_at = datetime.strptime(f"{date} {last['close_time']}", "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return None
    mins = (now - closed_at).total_seconds() / 60
    if mins < REENTRY_COOLDOWN_MIN:
        return f"距上次平仓仅{mins:.0f}分钟(需≥{REENTRY_COOLDOWN_MIN}分钟)"
    return None


def net_edge(price: float, shares: int) -> float:
    """这笔T做成了能净赚多少（比例）。

    目标毛利 = 触发阈值 − 回归带；再扣掉往返摩擦（佣金+印花税+双边滑点）。
    小额委托会被 5 元最低佣金吃穿：1,800 元名义的单子光佣金往返就 0.55%，
    保本要 0.8%，而目标毛利只有 0.9% —— 赢了净赚不到 2 块，输了止损亏 40 块。
    这种单子期望值本来就是负的。
    """
    return (T_THRESHOLD - T_CLOSE_BAND) - fees.breakeven_move_pct(price, shares)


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


def is_lunch_break(now: datetime | None = None) -> bool:
    """午休 11:30~13:00。

    存在的理由：`is_trading_time()` 在午休也返回 False，而 run() 一见非交易时段
    就把未平腿标成 carried（隔夜）。carried 的腿 `open_t_trades()` 查不到，
    下午开盘后**永远不会被平掉** —— 正T卖出的股票再也买不回来，仓位被永久改动。
    午休只是暂停，不是收盘，必须区分开。
    """
    now = now or datetime.now()
    if now.isoweekday() > 5:
        return False
    hm = now.hour * 100 + now.minute
    return 1130 < hm < 1300


def close_reason(leg: dict, dev: float, price: float, force_close: bool) -> str | None:
    """该不该平掉这条T腿？返回原因字符串，None = 继续持有。

    优先级：尾盘强平 > 反向止损 > 回归平仓。没有止损的话，正T卖出后价格一路
    上涨只能等到 14:50 才认输，那时亏损已经吃满。
    """
    if force_close:
        return "尾盘强平"
    open_px = float(leg["open_price"] or 0)
    if open_px <= 0:
        return None
    adverse = price / open_px - 1 if leg["direction"] == "positive" else 1 - price / open_px
    if adverse >= T_STOP_PCT:
        return f"止损(反向{adverse:.1%})"
    if leg["direction"] == "positive":
        return "回归平仓" if dev <= T_CLOSE_BAND else None       # 价格回落到VWAP附近 → 买回
    return "回归平仓" if dev >= -T_CLOSE_BAND else None          # 价格回升到VWAP附近 → 卖出


class IntradayTEngine:
    def __init__(self, watchlist: list[str] | None = None):
        self.account = PaperAccount()
        self.watchlist = watchlist or WATCHLIST
        self._vwap_cache: dict[str, tuple[float, float]] = {}  # sym -> (vwap, ts)
        self._warned_carried: set[int] = set()
        self._warned_edge: set[str] = set()
        self._warned_reentry: set[str] = set()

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
        logs: list[str] = self._carried_warnings()
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        now_hm = now.strftime("%H:%M:%S")

        # 1) Force-close window: 14:50+ close all open T legs at market
        force_close = now.hour * 100 + now.minute >= 1450
        allow_open = can_open_t(now)

        positions = self.account.positions
        open_all = store.open_t_trades()
        if not positions and not open_all:
            return logs

        symbols = list(set(positions) | {t["symbol"] for t in open_all})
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
            limit_up = spot.get("涨停价") or None
            limit_down = spot.get("跌停价") or None

            open_legs = [t for t in open_all if t["symbol"] == sym]

            # ---- close existing legs ----
            for leg in open_legs:
                reason = close_reason(leg, dev, price, force_close)
                if reason:
                    self._close_leg(leg, sym, price, now_hm, reason, limit_up, limit_down, logs)

            # ---- open new legs (AI decision, not blind rules) ----
            if not open_legs and allow_open and not force_close:
                base = positions.get(sym)
                base_shares = base["shares"] if base else 0
                shares = self.t_shares(base_shares)
                vol_ratio = spot.get("量比", 0)
                triggered = abs(dev) >= T_THRESHOLD and shares >= 100 and vol_ratio >= MIN_VOL_RATIO

                # 重入闸门：刚割掉的票别马上买回来（读库，不依赖内存冷却）
                if triggered:
                    block = reentry_block(sym, today, now)
                    if block:
                        triggered = False
                        if sym not in self._warned_reentry:
                            self._warned_reentry.add(sym)
                            logs.append(f"{now_hm} 🚫不重入 {sym}: {block}")

                # 经济性闸门：净利空间不够就别做，也别浪费一次 LLM 调用
                if triggered:
                    edge = net_edge(price, shares)
                    if edge < MIN_EDGE:
                        triggered = False
                        if sym not in self._warned_edge:
                            self._warned_edge.add(sym)
                            logs.append(f"{now_hm} 🚫跳过 {sym} 净利空间仅{edge:+.2%}"
                                        f"(需≥{MIN_EDGE:.2%})：{shares}股×{price:.2f}"
                                        f"={shares*price:,.0f}元，最低佣金吃穿了")

                if triggered and not ai_decision.in_cooldown(sym):
                    direction_hint = "sell_t" if dev > 0 else "buy_t"
                    decision = self._ask_ai(sym, spot, vwap, dev, direction_hint,
                                            positions.get(sym), now_hm, logs)
                    dt = f"{today} {now_hm}"
                    if decision and decision.action == "sell_t":
                        res = self.account.t_sell(dt, sym, price, shares,
                                                  limit_up=limit_up, limit_down=limit_down)
                        if res:
                            store.add_t_open(today, sym, "positive", now_hm,
                                             res["price"], shares, res["cost"])
                            logs.append(f"{now_hm} 🤖AI正T {sym} 卖{shares}股@{res['price']} "
                                        f"[{decision.confidence}] {decision.reason}")
                        else:
                            logs.append(f"{now_hm} ⚠️ 正T开仓被拒 {sym}: {self.account.last_reject}")
                    elif decision and decision.action == "buy_t":
                        res = self.account.t_buy(dt, sym, price, shares,
                                                 limit_up=limit_up, limit_down=limit_down)
                        if res:
                            store.add_t_open(today, sym, "reverse", now_hm,
                                             res["price"], shares, res["cost"])
                            logs.append(f"{now_hm} 🤖AI反T {sym} 买{shares}股@{res['price']} "
                                        f"[{decision.confidence}] {decision.reason}")
                        else:
                            logs.append(f"{now_hm} ⚠️ 反T开仓被拒 {sym}: {self.account.last_reject}")
                    elif decision:
                        logs.append(f"{now_hm} 🤖AI观望 {sym} (偏离{dev:+.1%}) {decision.reason}")

        return logs

    def _carried_warnings(self) -> list[str]:
        """隔夜未平的T腿意味着底仓被静默改动过，每个进程报一次直到人工处理。"""
        out = []
        for leg in store.carried_t_trades():
            if leg["id"] in self._warned_carried:
                continue
            self._warned_carried.add(leg["id"])
            drift = "底仓少了" if leg["direction"] == "positive" else "底仓多了"
            msg = (f"⚠️ 隔夜未平T腿 #{leg['id']} {leg['symbol']} "
                   f"{'正T' if leg['direction'] == 'positive' else '反T'} {leg['shares']}股 "
                   f"@{leg['open_price']}（{leg['date']} {leg['open_time']}）"
                   f"—— {drift}{leg['shares']}股，需人工处理")
            out.append(msg)
            logger.warning(msg)
        return out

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
        return decision

    def _close_leg(self, leg: dict, sym: str, price: float, now_hm: str, reason: str,
                   limit_up: float | None, limit_down: float | None,
                   logs: list[str]) -> None:
        """Close one T leg. P&L comes from the stored leg, so a restart between
        open and close no longer wipes it out."""
        shares = leg["shares"]
        # 平仓走当天的日期：隔夜腿用 leg['date'] 会绕过 T+1 检查
        dt = f"{datetime.now():%Y-%m-%d} {now_hm}"
        if leg["direction"] == "positive":
            res = self.account.t_buy(dt, sym, price, shares,
                                     limit_up=limit_up, limit_down=limit_down)
            tag = "正T平仓(买回)"
        else:
            res = self.account.t_sell(dt, sym, price, shares,
                                      limit_up=limit_up, limit_down=limit_down)
            tag = "反T平仓(卖出)"
        if not res:
            logs.append(f"{now_hm} ⚠️ {tag}失败 {sym}: {self.account.last_reject}")
            return
        pnl = store.t_leg_pnl(leg, res["price"], res["cost"])
        store.close_t(leg["id"], now_hm, res["price"], round(res["cost"], 2), round(pnl, 2))
        logs.append(f"{now_hm} {tag} {sym} {shares}股@{res['price']} "
                    f"[{reason}] T盈亏 {pnl:+.0f}元")

    # ------------------------------------------------------------------ #
    # main loop
    # ------------------------------------------------------------------ #
    def carry_open_legs(self) -> list[str]:
        """收盘仍未平仓 → 标记 carried 并告警：底仓已经被改动，不是无害状态。"""
        msgs = []
        for leg in store.open_t_trades():
            drift = f"底仓少{leg['shares']}股" if leg["direction"] == "positive" \
                else f"底仓多{leg['shares']}股"
            note = f"{datetime.now():%Y-%m-%d %H:%M} 收盘未平仓，{drift}"
            store.carry_t(leg["id"], note)
            msg = (f"⚠️ 收盘遗留T腿 #{leg['id']} {leg['symbol']} "
                   f"{'正T' if leg['direction'] == 'positive' else '反T'} @{leg['open_price']} "
                   f"—— {drift}，明日需人工处理")
            logger.warning(msg)
            msgs.append(msg)
        return msgs

    def run(self, interval: float = 5.0) -> None:
        print(f"[做T引擎] 启动，轮询 {interval}s，阈值 ±{T_THRESHOLD:.1%}，"
              f"回归带 ±{T_CLOSE_BAND:.1%}，止损 {T_STOP_PCT:.1%}，Ctrl+C 停止")
        while True:
            if is_trading_time():
                try:
                    logs = self.scan_once()
                    for line in logs:
                        print(f"[做T] {line}", flush=True)
                except Exception as exc:
                    print(f"[做T] 扫描异常: {type(exc).__name__}: {exc}", flush=True)
            elif is_lunch_break():
                # 午休不是收盘：腿原样留着，下午 13:00 继续管
                time.sleep(60)
                continue
            else:
                for msg in self.carry_open_legs():
                    print(f"[做T] {msg}", flush=True)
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
                today = datetime.now().strftime("%Y-%m-%d")
                spots = get_tencent_spots(list(positions))
                for sym in positions:
                    s = spots.get(sym)
                    v = engine.vwap(sym)
                    if s and v:
                        dev = s["最新价"] / v - 1
                        avail = engine.account.sellable(sym, today)
                        print(f"  {s['名称']}({sym}): 现价{s['最新价']} VWAP {v:.2f} "
                              f"偏离 {dev:+.2%} 量比{s.get('量比', '-')} "
                              f"可卖{avail}/{positions[sym]['shares']}股")
    else:
        engine.run(interval=args.interval)


if __name__ == "__main__":
    main()
