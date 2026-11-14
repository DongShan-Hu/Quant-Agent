"""影子判断的只读路径评价与历史场景回放。

回放不调用AI、不写数据库、不推送。它只构造“当时能看到什么”的事件包，供人工
检查上下文和后续注入假模型验证时序；绝不把完整一天的数据提前放进单次事件。
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

import pandas as pd

from . import costs, history, indicators, journal, live_brain, live_journal, settings


def _direction_return(entry: float, future: pd.DataFrame, direction: str) -> float | None:
    """未来固定分钟到期收盘的方向收益（%）；仅对 BUY_T / SELL_T 评分，PASS(NONE) 不评。"""
    if future.empty or not entry or direction not in ("BUY_T", "SELL_T"):
        return None
    px = float(future["close"].iloc[-1])
    if direction == "SELL_T":
        return (entry - px) / entry * 100
    return (px - entry) / entry * 100


def _favorable_return(entry: float, future: pd.DataFrame, direction: str) -> float | None:
    """未来窗口内最大有利极值（MFE，仅作路径参考，不再覆盖 fwd_*m_pct 主指标）。"""
    if future.empty or not entry or direction not in ("BUY_T", "SELL_T"):
        return None
    if direction == "SELL_T":
        px = float(future["low"].min())
        return (entry - px) / entry * 100
    px = float(future["high"].max())
    return (px - entry) / entry * 100


def grade_forwards(db, code: str | None = None, date: str | None = None) -> dict:
    """给影子判断补5/15/30分钟到期方向收益与MFE参考；PASS 不评分，只用未来数据。"""
    date = date or datetime.now().strftime("%Y-%m-%d")
    updated = 0
    for row in live_journal.ungraded_forward(db, date, code):
        if row.get("direction") not in ("BUY_T", "SELL_T"):
            continue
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
            close_ret = _direction_return(float(row["asked_price"]), future, row["direction"])
            fav_ret = _favorable_return(float(row["asked_price"]), future, row["direction"])
            if close_ret is not None:
                values[f"fwd_{mins}m_pct"] = close_ret
            if fav_ret is not None:
                values[f"fwd_{mins}m_favorable_pct"] = fav_ret
        if values:
            live_journal.update_forward(db, row["id"], values)
            updated += 1
    return {"date": date, "updated": updated}


def evaluate_shadow_outcomes(rows: list[dict], cfg: dict, dedup_min: int = 5) -> dict:
    """用真实止盈/止损/尾盘路径和单边+印花税成本评估实时AI候选波次。

    与 fwd_*m_favorable_pct（仅最大有利波动、无止损顺序且高频重复）区分开：
    同一股票同一方向在 dedup_min 分钟内的连续 CANDIDATE 合并为一个波次，
    方向切换单独计入 flips，避免“每几秒喊一次刷出 96% 假胜率”。
    """
    live_rows = [r for r in rows if r.get("source", "live") == "live"]
    candidates = [
        r for r in live_rows
        if r.get("eligible") and r.get("action") == "CANDIDATE"
        and r.get("direction") in ("BUY_T", "SELL_T")
    ]
    candidates.sort(key=lambda r: (str(r.get("code") or ""), str(r.get("asked_at") or "")))

    profiles = {p["stock_code"]: p for p in cfg.get("profiles", [])}
    force_hm = settings.hm(cfg.get("force_close_at", "14:52"))
    default_tp = settings.DEFAULT_THRESHOLDS["target_profit_rate"]
    default_sl = settings.DEFAULT_THRESHOLDS["hard_stop_loss"]

    store_cache: dict[str, pd.DataFrame | None] = {}
    day_cache: dict[tuple[str, str], pd.DataFrame] = {}
    last_wave: dict[tuple[str, str], tuple[str, pd.Timestamp]] = {}
    flips = 0
    episodes: list[dict] = []

    for r in candidates:
        code = str(r.get("code") or "")
        date = str(r.get("date") or "")[:10]
        direction = str(r.get("direction") or "")
        ts = pd.Timestamp(r["asked_at"])
        key = (code, date)
        prev = last_wave.get(key)
        if prev is not None:
            prev_dir, prev_ts = prev
            if prev_dir != direction:
                flips += 1
            elif (ts - prev_ts).total_seconds() < dedup_min * 60:
                continue
        last_wave[key] = (direction, ts)

        if key not in day_cache:
            if code not in store_cache:
                store_cache[code] = history.load_store(code)
            raw = store_cache[code]
            if raw is not None and not raw.empty:
                d = raw[raw["datetime"].dt.strftime("%Y-%m-%d") == date].sort_values("datetime").reset_index(drop=True)
                if not d.empty:
                    d = d.copy()
                    d["hm"] = d["datetime"].dt.hour * 100 + d["datetime"].dt.minute
                day_cache[key] = d
            else:
                day_cache[key] = pd.DataFrame()
        day = day_cache[key]
        ep = {"code": code, "date": date, "asked_at": str(r.get("asked_at")), "direction": direction,
              "result": None, "net": None, "minutes": None}
        if not day.empty:
            idx = day.index[day["datetime"] <= ts]
            if len(idx):
                i = int(idx[-1])
                entry = float(r.get("asked_price") or day.loc[i, "close"])
                th = profiles.get(code, {}).get("historical_thresholds", {})
                tp = float(th.get("target_profit_rate", default_tp))
                sl = float(th.get("hard_stop_loss", default_sl))
                cost_pct = costs.round_trip_pct(cfg, entry)
                o = history.outcome(day, i, direction, tp, sl, force_hm, cost_pct, entry=entry)
                ep.update({"result": o["result"], "net": o["net"], "minutes": o["minutes"], "cost": cost_pct})
        episodes.append(ep)

    graded = [e for e in episodes if e["net"] is not None]
    wins = sum(1 for e in graded if e["net"] > 0)
    tp_n = sum(1 for e in graded if e["result"] == "止盈")
    sl_n = sum(1 for e in graded if e["result"] == "止损")
    per_stock: dict[str, dict] = {}
    for e in graded:
        st = per_stock.setdefault(e["code"], {"episodes": 0, "wins": 0, "tp": 0, "sl": 0, "sum_net": 0.0})
        st["episodes"] += 1
        st["wins"] += int(e["net"] > 0)
        st["tp"] += int(e["result"] == "止盈")
        st["sl"] += int(e["result"] == "止损")
        st["sum_net"] += float(e["net"])
    return {
        "raw_candidates": sum(1 for r in live_rows if r.get("action") == "CANDIDATE"),
        "eligible_candidates": len(candidates),
        "episodes": len(episodes),
        "graded_episodes": len(graded),
        "tp": tp_n,
        "sl": sl_n,
        "wins": wins,
        "win_rate": (wins / len(graded)) if graded else None,
        "avg_net": (sum(e["net"] for e in graded) / len(graded)) if graded else None,
        "sum_net": sum(e["net"] for e in graded),
        "flips": flips,
        "per_stock": per_stock,
        "recent": episodes,
    }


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
        db = journal.conn()
        res = grade_forwards(db, code=args.code, date=args.date)
        d = args.date or datetime.now().strftime("%Y-%m-%d")
        rows = live_journal.judgements_on(db, d, limit=100000)
        if args.code:
            rows = [r for r in rows if r.get("code") == args.code]
        res["executable"] = evaluate_shadow_outcomes(rows, settings.load())
        res["executable"].pop("recent", None)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
