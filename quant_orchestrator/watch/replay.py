"""影子判断的只读路径评价与历史场景回放。

回放不调用AI、不写数据库、不推送。它只构造“当时能看到什么”的事件包，供人工
检查上下文和后续注入假模型验证时序；绝不把完整一天的数据提前放进单次事件。
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

import pandas as pd

from . import history, indicators, journal, live_brain, live_journal, settings


def _direction_return(entry: float, future: pd.DataFrame, direction: str) -> float:
    """分钟close的近似路径收益，仅评价方向；不声称模拟五档可成交价格。"""
    if future.empty or not entry:
        return 0.0
    if direction == "SELL_T":
        px = float(future["low"].min())
        return (entry - px) / entry * 100
    px = float(future["high"].max())
    return (px - entry) / entry * 100


def grade_forwards(db, code: str | None = None, date: str | None = None) -> dict:
    """给影子判断补5/15/30分钟方向收益；只使用判断时点之后的数据。"""
    date = date or datetime.now().strftime("%Y-%m-%d")
    updated = 0
    for row in live_journal.ungraded_forward(db, date, code):
        df = history.load_store(row["code"])
        if df is None or df.empty:
            continue
        day = df[df["datetime"].dt.strftime("%Y-%m-%d") == row["date"]].sort_values("datetime")
        t = pd.Timestamp(row["asked_at"])
        values = {}
        for mins in (5, 15, 30):
            future = day[(day["datetime"] > t) & (day["datetime"] <= t + pd.Timedelta(minutes=mins))]
            if future.empty or day["datetime"].max() < t + pd.Timedelta(minutes=mins):
                continue
            values[f"fwd_{mins}m_pct"] = _direction_return(float(row["asked_price"]), future, row["direction"])
            if row["direction"] in ("BUY_T", "SELL_T"):
                values[f"fwd_{mins}m_favorable_pct"] = values[f"fwd_{mins}m_pct"]
        if values:
            live_journal.update_forward(db, row["id"], values)
            updated += 1
    return {"date": date, "updated": updated}


def build_replay_event(cfg: dict, code: str, date: str, hm: str,
                       memory: dict | None = None, hypothesis_log: list | None = None,
                       sequence: int = 1) -> dict:
    """按指定时刻截断四路数据；返回事件包，供检查/外部测试注入模型。"""
    p = next((p for p in cfg["profiles"] if p["stock_code"] == code), None)
    if p is None:
        raise ValueError(f"未配置 {code}")
    cutoff = pd.Timestamp(f"{date} {hm[:2]}:{hm[2:]}")
    frames = {}
    for role, symbol in settings.symbols_of(p).items():
        df = history.load_store(symbol)
        if df is None:
            raise ValueError(f"{symbol} 没有历史分时")
        df = indicators.add(df, is_index=history.is_index(symbol))
        frames[role] = df[df["datetime"] <= cutoff].reset_index(drop=True)
        if frames[role].empty:
            raise ValueError(f"{symbol} 在 {cutoff} 前没有数据")
    row = frames["stock"].iloc[-1]
    quote = {"最新价": float(row["close"]), "昨收": float(row["prev_close"]),
             "涨跌幅": float(row["chg"]) * 100, "时间": cutoff.strftime("%Y%m%d%H%M%S")}
    version = live_brain.market_fingerprint(code, quote, frames)
    event = live_brain.build_event(cutoff.to_pydatetime(), version, p, quote, frames,
                                   int(cfg.get("live_ai_bars", 45)), {"stock": quote})
    event["sequence"] = sequence
    event["source"] = "replay"
    event["hypothesis_log"] = hypothesis_log or []
    event["replay_memory"] = memory or {}
    return event


def main() -> int:
    ap = argparse.ArgumentParser(description="实时AI影子：只读回放 / 后续路径评价")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("event", help="构造指定时刻的事件包，不调用AI")
    r.add_argument("code")
    r.add_argument("date")
    r.add_argument("hm", help="HHMM，例如1112")
    g = sub.add_parser("grade", help="补5/15/30分钟方向评价，不调用AI")
    g.add_argument("--date")
    g.add_argument("--code")
    args = ap.parse_args()
    if args.cmd == "event":
        event = build_replay_event(settings.load(), args.code, args.date, args.hm)
        print(json.dumps(event, ensure_ascii=False, indent=2, default=str))
    else:
        print(grade_forwards(journal.conn(), code=args.code, date=args.date))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
