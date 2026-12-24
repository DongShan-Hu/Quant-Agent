"""隔夜虚拟出场。按同标的、同交易日、同分钟优先使用快照，缺失才用区间行情。"""
from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from math import isfinite

import pandas as pd

from . import costs

SnapshotLoader = Callable[[str, str], list[tuple[str, float]]]
# 快照一般每 3 秒一条。延迟情景只容许目标时点后短暂的采样偏差。
LAG_TOLERANCE_SECONDS = 10


def stop_price(entry: float, side: str, sl: float, code: str | None) -> float:
    return costs.round_price(entry * (1 - sl if side == "BUY_T" else 1 + sl), code)


def _positive(value) -> bool:
    return pd.notna(value) and isfinite(float(value)) and float(value) > 0


def _in_session(t: time) -> bool:
    return time(9, 30) <= t <= time(11, 30) or time(13) <= t <= time(15)


def _delays(ticks, when, entry, sign, cost):
    estimates = {}
    for lag in (10, 30):
        requested = when + timedelta(seconds=lag)
        i = bisect_left(ticks, (requested,))
        quote = None
        if i < len(ticks):
            ts, px = ticks[i]
            if (ts - requested).total_seconds() <= LAG_TOLERANCE_SECONDS:
                quote = {"ts": str(ts), "price": px, "net": sign * (px / entry - 1) - cost}
        estimates[str(lag)] = quote
    return estimates


def scan_day(day: pd.DataFrame | date, *, code: str | None, loader: SnapshotLoader | None,
             buy: bool, entry: float, target: float, stop: float, arm_hm: int,
             end_hm: int, cost: float) -> dict:
    """分钟线以结束时间标记。09:40:01 的报价属于 09:41 这根，09:40 的极值在护栏前。"""
    snapshot_only = isinstance(day, date)
    session = day if snapshot_only else day["datetime"].iloc[0].date()
    end = datetime.combine(session, time(end_hm // 100, end_hm % 100))
    arm = datetime.combine(session, time(arm_hm // 100, arm_hm % 100))
    sign = 1 if buy else -1
    target = round(target, 10)  # 以收益率还原 10.14 等目标价时消除浮点尾差
    bars = {}
    for bar in (() if snapshot_only else day.itertuples(index=False)):
        ts = bar.datetime.to_pydatetime()
        if ts > end or not _in_session(ts.time()) or not _positive(getattr(bar, "volume", 1)):
            continue
        if all(_positive(x) for x in (bar.high, bar.low, bar.close)):
            bars[ts] = bar

    # 只在已进入隔夜分支后读取。快照独立参与排序，分钟文件中断时也能抓到触发。
    ticks = []
    if loader and code:
        for raw_ts, px in loader(code, str(session)):
            ts = datetime.fromisoformat(raw_ts)
            if ts.date() == session and ts <= end and _in_session(ts.time()) and _positive(px):
                ticks.append((ts, float(px)))
        ticks.sort(key=lambda item: item[0])
    by_end = {}
    for ts, px in ticks:
        edge = ts.replace(second=0, microsecond=0) + timedelta(minutes=1)
        if ts.time() == time(11, 30) or ts == end:
            edge = ts
        by_end.setdefault(edge, []).append((ts, px))

    def hit(when, source, price, stopped, edge):
        result = {"result": "止损" if stopped else "止盈", "source": source, "ts": str(when),
                  "minutes": None if snapshot_only else int(day["datetime"].searchsorted(edge, side="right"))}
        if stopped:
            result["v_exit"] = {
                "source": source, "ts": str(when), "price": price, "stop": stop,
                "delays": (_delays(ticks, when, entry, sign, cost) if source == "snapshot"
                           else {"10": None, "30": None}),
            }
        return result

    for edge in sorted(bars.keys() | by_end.keys()):
        if edge in by_end:
            for ts, px in by_end[edge]:
                if sign * (px - target) >= 0:
                    return hit(ts, "snapshot", target, False, edge)
                if ts >= arm and sign * (px - stop) <= 0:
                    return hit(ts, "snapshot", px, True, edge)
            continue
        bar = bars[edge]
        # 无快照时同一分钟两边都碰按止损估算。越线开盘按开盘价，
        # 缺开盘价时只能按越线收盘价或区间触线估算，不能推断秒级延迟。
        if edge > arm and (bar.low <= stop if buy else bar.high >= stop):
            op = getattr(bar, "open", None)
            if _positive(op) and sign * (op - stop) <= 0:
                return hit(edge - timedelta(minutes=1), "minute_open", float(op), True, edge)
            if not _positive(op) and sign * (bar.close - stop) <= 0:
                return hit(edge, "minute_close", float(bar.close), True, edge)
            return hit(edge, "minute_stop", stop, True, edge)
        if sign * ((bar.high if buy else bar.low) - target) >= 0:
            return hit(edge, "minute", target, False, edge)

    # 到期时要求有对应的收盘价，避免用午休、停牌前或限时之后的价格结账。
    close = float(bars[end].close) if end in bars else None
    if close is None and ticks and ticks[-1][0] == end:
        close = ticks[-1][1]
    return {"observed": bool(bars or ticks), "close": close}
