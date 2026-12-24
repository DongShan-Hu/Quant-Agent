"""历史分时库 + 每日校准 + 历史同形态胜率（PDF 的 Step 1「胜率回测器」）。

    分时库：data/ai_watch_minutes/{代码}.parquet，新浪 1 分钟线（每次只能拿约 8 个交易日，
            所以每天收盘后跑一次 calibrate 把当天滚进去，库会越来越长）。
    校准：  用最近 calib_days 天的分钟偏离分布，取 85% 极值分位作为这只票自己的
            vwap_bias_buy / vwap_bias_sell。
    胜率：  把三个算子在最近 stats_days 天的历史上原样重放（同一份 rules 代码），每天每个算子取第一次触发，
            按配置的日内与隔夜护栏对账，缺少快照时用分钟线估价。
            结果写进 data/ai_watch_calib.json，盘中触发时直接查。
    样本少于 10 次时，胜率只作参考（网页和推送里都会标出样本数）。
"""
from __future__ import annotations

import json
import os
import time
from datetime import date as Date, datetime, timedelta
from pathlib import Path

import pandas as pd

from ..log import get_logger
from . import costs, indicators, overnight, rules
from .feed import tsym
from .settings import CALIB_PATH, DEFAULT_THRESHOLDS, ROOT, hm, symbols_of

logger = get_logger(__name__)
STORE = ROOT / "data" / "ai_watch_minutes"
TRADE_CAL_PATH = ROOT / "data" / "a_share_trade_days.json"
GRADE_DEFER_MAX_CALENDAR_DAYS = 10


def is_index(symbol: str) -> bool:
    s = tsym(symbol)
    return (s.startswith("sh000") or s.startswith("sz399"))


def fetch_sina_1m(symbol: str) -> pd.DataFrame | None:
    os.environ.setdefault("TQDM_DISABLE", "1")
    import akshare as ak
    for attempt in range(3):
        try:
            d = ak.stock_zh_a_minute(symbol=tsym(symbol), period="1")
            if d is None or d.empty:
                return None
            out = pd.DataFrame({"datetime": pd.to_datetime(d["day"])})
            for c in ("open", "high", "low", "close", "volume", "amount"):
                out[c] = pd.to_numeric(d[c], errors="coerce")
            return out.dropna(subset=["close"])
        except Exception as exc:
            logger.debug("%s 1分钟线第%d次失败: %s", symbol, attempt + 1, type(exc).__name__)
            time.sleep(2 * (attempt + 1))
    return None


def update_store(symbols: list[str]) -> dict[str, int]:
    """把新浪最近约 8 天的 1 分钟线并进本地库。返回每个代码现有的交易日数。"""
    STORE.mkdir(parents=True, exist_ok=True)
    out = {}
    for s in symbols:
        new = fetch_sina_1m(s)
        f = STORE / f"{tsym(s)}.parquet"
        old = pd.read_parquet(f) if f.exists() else None
        if new is not None:
            df = pd.concat([old, new]) if old is not None else new
            df = df.drop_duplicates("datetime", keep="last").sort_values("datetime").reset_index(drop=True)
            df.to_parquet(f)
        else:
            df = old
        out[s] = 0 if df is None else int(df["datetime"].dt.date.nunique())
    return out


def load_store(symbol: str) -> pd.DataFrame | None:
    f = STORE / f"{tsym(symbol)}.parquet"
    return pd.read_parquet(f) if f.exists() else None


# --------------------------------------------------------------------------- #
# 对账：三段式纪律（日内止盈/硬止损 + 尾盘幸存单隔夜接回 + 09:40 宽止损/限时平仓）
# --------------------------------------------------------------------------- #
def outcome(
    day: pd.DataFrame,
    i: int,
    side: str,
    tp: float,
    sl: float,
    force_hm: int,
    cost: float,
    entry: float | None = None,
    future_days: list[pd.DataFrame | Date] | None = None,
    overnight_sl: float | None = None,
    overnight_sl_hm: int = 940,
    max_hold_days: int = 2,
    day0_tail_hm: int | None = None,
    code: str | None = None,
    snapshot_loader: overnight.SnapshotLoader | None = None,
) -> dict:
    """day = 一天的分钟表（含 high/low/close/hm），i = 触发的那一分钟。

    entry 显式给出时按它成交（实盘信号用推送价/触发价）；否则退回该分钟收盘价（历史回放）。
    当传入 future_days 且 max_hold_days > 0 时，执行三段式护栏对账：
      1. 当日盘中严守日内止盈 tp / 硬止损 sl（未开启隔夜截断至 force_hm；开启隔夜并传
         day0_tail_hm=1457 时，14:53–14:57 连续竞价触及止盈/硬止损亦计入当日结果）；
      2. 尾盘未触及止盈止损的幸存单不强平，结转至后续交易日；
      3. 次日起止盈 target 全天有效；每日 overnight_sl_hm（默认 09:40）起启用隔夜宽止损
         max(sl, overnight_sl)；跨满 max_hold_days 仍未平仓则于尾盘 force_hm 收盘价了结。
    """
    entry = float(entry if entry is not None else day["close"].iloc[i])
    buy = side == "BUY_T"
    target = entry * (1 + tp) if buy else entry * (1 - tp)
    stop = entry * (1 - sl) if buy else entry * (1 + sl)
    t0 = day["datetime"].iloc[i]
    d0_limit = max(int(force_hm), int(day0_tail_hm)) if day0_tail_hm is not None else int(force_hm)
    for j in range(i + 1, len(day)):
        if int(day["hm"].iloc[j]) > d0_limit:
            break
        h, low = float(day["high"].iloc[j]), float(day["low"].iloc[j])
        hit_t = h >= target if buy else low <= target
        hit_s = low <= stop if buy else h >= stop
        mins = (day["datetime"].iloc[j] - t0).total_seconds() / 60
        if hit_s:                       # 同一分钟两边都碰到：保守算止损
            return {"result": "止损", "gross": -sl, "net": -sl - cost, "minutes": mins,
                    "overnight": False, "days_held": 0}
        if hit_t:
            return {"result": "止盈", "gross": tp, "net": tp - cost, "minutes": mins,
                    "overnight": False, "days_held": 0}

    span_days = (
        [d for d in (future_days or [])[:int(max_hold_days)] if isinstance(d, Date) or (d is not None and not d.empty)]
        if int(day["hm"].iloc[i]) <= force_hm and int(max_hold_days) > 0
        else []
    )
    if span_days:
        eff_ov_sl = max(float(sl), float(overnight_sl if overnight_sl is not None else 0.020))
        ov_stop = overnight.stop_price(entry, side, eff_ov_sl, code)
        cum_mins = float(max(0, len(day) - 1 - i))
        for d_idx, nxt_day in enumerate(span_days, start=1):
            scan = overnight.scan_day(
                nxt_day, code=code, loader=snapshot_loader, buy=buy, entry=entry,
                target=target, stop=ov_stop, arm_hm=int(overnight_sl_hm),
                end_hm=force_hm if d_idx == int(max_hold_days) else 1500, cost=cost,
            )
            if scan.get("result"):
                gross = tp
                if "v_exit" in scan:
                    gross = (1 if buy else -1) * (scan["v_exit"]["price"] / entry - 1)
                minutes = (cum_mins + scan["minutes"]
                           if cum_mins is not None and scan["minutes"] is not None else None)
                return {**scan, "gross": gross, "net": gross - cost,
                        "minutes": minutes, "overnight": True, "days_held": d_idx}
            if not scan["observed"] or (d_idx == len(span_days) and scan["close"] is None):
                return {"result": "行情不足", "gross": None, "net": None, "minutes": None,
                        "overnight": True, "days_held": d_idx}
            cum_mins = None if isinstance(nxt_day, Date) or cum_mins is None else cum_mins + len(nxt_day)
        px = scan["close"]
        gross = (px / entry - 1) if buy else (1 - px / entry)
        return {"result": "尾盘了结", "gross": gross, "net": gross - cost, "minutes": None,
                "overnight": True, "days_held": len(span_days)}

    after = day.iloc[i:]
    last = after[after["hm"] <= force_hm]
    px = float(last["close"].iloc[-1]) if len(last) else entry
    gross = (px / entry - 1) if buy else (1 - px / entry)
    return {"result": "尾盘了结", "gross": gross, "net": gross - cost, "minutes": None,
            "overnight": False, "days_held": 0}


def grade_signal(s: dict, cfg: dict, full_df: pd.DataFrame | None, as_of: datetime,
                 snapshot_loader: overnight.SnapshotLoader | None = None) -> dict | None:
    """正式补对账与历史复算共用，仅读取外部提供的行情。None 表示无法可靠估价。"""
    if full_df is None or full_df.empty or not all(s.get(k) for k in ("price", "target", "stop")):
        return None
    date = s["date"]
    limit = int(cfg.get("overnight_max_days", 2)) if cfg.get("overnight_hold_enabled", True) else 0
    force = hm(cfg["force_close_at"])
    if pd.Timestamp(s["ts"]) > as_of:
        return None
    selected = full_df[full_df["datetime"].between(pd.Timestamp(date), as_of)].sort_values("datetime").copy()
    selected["hm"] = selected["datetime"].dt.hour * 100 + selected["datetime"].dt.minute
    frames = []
    for _, frame in selected.groupby(selected["datetime"].dt.date):
        frames.append(frame.reset_index(drop=True))
        if len(frames) >= limit + 1:
            break
    if not frames or str(frames[0]["datetime"].iloc[0].date()) != date:
        return None
    day = frames[0]
    day_date = day["datetime"].iloc[0].date()
    age = (as_of.date() - day_date).days
    future = {f["datetime"].iloc[0].date(): f for f in frames[1:]}
    later = []
    for offset in range(1, age + 1):
        if len(later) >= limit:
            break
        candidate = day_date + timedelta(days=offset)
        if candidate in future:
            later.append(future[candidate])
        elif is_calendar_open_day(str(candidate)) is True:
            # 整天缺分钟时只看当日快照，不能跳过缺失日把后一天提前。
            later.append(candidate)

    def available_quotes(code: str, day_str: str):
        if snapshot_loader is None:
            return []
        quotes = snapshot_loader(code, day_str)
        if day_str == str(as_of.date()):
            return [(ts, px) for ts, px in quotes if datetime.fromisoformat(ts) <= as_of]
        return quotes

    i = int(day["datetime"].searchsorted(pd.Timestamp(s["ts"]), side="right")) - 1
    if i < 0:
        return None
    entry = float(s["price"])
    cost = s.get("cost_pct")
    if cost is None:
        cost = costs.round_trip_pct(cfg, entry, s.get("shares"), code=s["code"])

    def replay(days):
        return outcome(
            day, i, s["side"], abs(s["target"] / entry - 1), abs(s["stop"] / entry - 1), force,
            cost, entry=entry, future_days=days, overnight_sl=float(cfg.get("overnight_stop_loss", 0.020)),
            overnight_sl_hm=hm(str(cfg.get("overnight_sl_start_at") or "09:40")), max_hold_days=limit,
            day0_tail_hm=1457 if limit > 0 else None, code=s["code"],
            snapshot_loader=available_quotes if snapshot_loader else None,
        )

    o = replay(later)
    # D-021：仅幸存单等后续行情。缺少到期价时即使超时也不能虚构平仓。
    if o["result"] == "行情不足" and age > GRADE_DEFER_MAX_CALENDAR_DAYS:
        # 仅去掉末端没有任何行情的日历占位，延用 D-021 超时兜底。
        # 中间断档、已到期但只有部分行情时保持待核，不能改用更早的价格。
        while later and isinstance(later[-1], Date) and not available_quotes(s["code"], str(later[-1])):
            later.pop()
        o = replay(later)
    deferred = (int(day["hm"].iloc[i]) <= force and age <= GRADE_DEFER_MAX_CALENDAR_DAYS
                and (o["result"] == "行情不足" or (o["result"] == "尾盘了结" and len(later) < limit)))
    if not deferred and o["net"] is None:
        return None
    return {**o, "cost_pct": cost, "deferred": deferred}


def replay_events(
    a: pd.DataFrame,
    th: dict,
    cfg: dict,
    future_a: pd.DataFrame | None = None,
    code: str | None = None,
    snapshot_loader: overnight.SnapshotLoader | None = None,
) -> list[dict]:
    """在已对齐的历史分钟表上重放三个算子；每天每个算子只取第一次触发。

    同时给出含滑点压力成本（`net`）与真实限价零滑点成本（`net_limit`），全部由 `costs` 现算。
    """
    ev = rules.evaluate(a, th, cfg)
    cost = costs.stress_round_trip_pct(cfg, code=code)
    cost_limit = costs.round_trip_pct(cfg, slippage=0.0, code=code)
    ov_enabled = bool(cfg.get("overnight_hold_enabled", True))
    ov_sl = float(cfg.get("overnight_stop_loss", 0.020))
    ov_sl_hm = hm(str(cfg.get("overnight_sl_start_at") or "09:40"))
    max_hold_days = int(cfg.get("overnight_max_days", 2)) if ov_enabled else 0
    day0_tail_hm = 1457 if (ov_enabled and max_hold_days > 0) else None
    day_frames: dict = {}
    if ov_enabled and max_hold_days > 0:
        if future_a is not None and not future_a.empty:
            for fd, fdf in future_a.groupby("day", sort=True):
                day_frames[fd] = fdf.reset_index(drop=True)
        for fd, fdf in a.groupby("day", sort=True):
            day_frames.setdefault(fd, fdf.reset_index(drop=True))
    sorted_all_days = sorted(day_frames)
    out = []
    for day, d in ev.groupby("day", sort=True):
        d = d.reset_index(drop=True)
        later = ([day_frames[fd] for fd in sorted_all_days if fd > day][:max_hold_days]
                 if ov_enabled and max_hold_days > 0 else None)
        for op, side in rules.OPS.items():
            idx = d.index[d[f"op_{op}"]]
            if len(idx) == 0:
                continue
            i = int(idx[0])
            r = outcome(
                d, i, side, th["target_profit_rate"], th["hard_stop_loss"],
                hm(cfg["force_close_at"]), cost,
                future_days=later, overnight_sl=ov_sl, overnight_sl_hm=ov_sl_hm,
                max_hold_days=max_hold_days, day0_tail_hm=day0_tail_hm, code=code,
                snapshot_loader=snapshot_loader,
            )
            # 最新交易日还有隔夜机会的单子尚未定论，不能算进校准胜负。
            if r["net"] is None or (r["result"] == "尾盘了结" and len(later or []) < max_hold_days
                                    and int(d["hm"][i]) <= hm(cfg["force_close_at"])):
                continue
            out.append({"op": op, "side": side, "date": str(day), "time": f"{int(d['hm'][i]):04d}",
                        "dev": float(d["dev"][i]), "spread": float(d["l_chg"][i] - d["chg"][i]),
                        "cost": cost, "cost_limit": cost_limit,
                        "net_limit": r["gross"] - cost_limit, **r})
    return out


def summarize(events: list[dict], n_days: int) -> dict:
    out = {}
    weeks = max(n_days / 5, 1e-9)
    for op in rules.OPS:
        e = [x for x in events if x["op"] == op]
        wins = [x for x in e if x["result"] == "止盈"]
        out[op] = {
            "n": len(e), "wins": len(wins),
            "win_rate": len(wins) / len(e) if e else None,
            "avg_minutes": sum(x["minutes"] for x in wins) / len(wins) if wins else None,
            "avg_net": sum(x["net"] for x in e) / len(e) if e else None,
            "avg_net_limit": sum(x.get("net_limit", x["net"]) for x in e) / len(e) if e else None,
            "per_week": len(e) / weeks,
            "recent": e[-8:],
        }
    return out


def frames_for(profile: dict, days: int, min_bars: int = 200) -> dict[str, pd.DataFrame] | None:
    """按自然日切片；少于 min_bars 根的残缺日直接丢掉（半日数据会把分位数带偏）。"""
    out = {}
    for role, sym in symbols_of(profile).items():
        df = load_store(sym)
        if df is None or df.empty:
            return None
        counts = df.groupby(df["datetime"].dt.date).size()
        full_days = [d for d, n in counts.items() if int(n) >= int(min_bars)]
        keep = sorted(full_days)[-days:]
        if not keep:
            return None
        df = df[df["datetime"].dt.date.isin(keep)]
        out[role] = indicators.add(df, is_index=is_index(sym))
    return out


def _median_amp(stock_df: pd.DataFrame, cal_days: list) -> float | None:
    """计算给定交易日内的日内振幅中位数 (high.max - low.min) / first_price。"""
    if "close" not in stock_df.columns and "open" not in stock_df.columns:
        return None
    sub = stock_df[stock_df["day"].isin(cal_days)]
    if sub.empty:
        return None
    amps = []
    has_open = "open" in sub.columns
    has_close = "close" in sub.columns
    has_high = "high" in sub.columns
    has_low = "low" in sub.columns
    for _, d in sub.groupby("day", sort=False):
        first_open = d["open"].iloc[0] if has_open else None
        base_raw = first_open if (first_open is not None and pd.notna(first_open) and float(first_open) > 0) else (
            d["close"].iloc[0] if has_close else None
        )
        if base_raw is None or pd.isna(base_raw) or float(base_raw) <= 0:
            continue
        base = float(base_raw)
        hi_col = "high" if has_high else ("close" if has_close else "open")
        lo_col = "low" if has_low else ("close" if has_close else "open")
        hi, lo = float(d[hi_col].max()), float(d[lo_col].min())
        amps.append((hi - lo) / base)
    return float(pd.Series(amps).median()) if amps else None


def _bias_thresholds(
    stock_df: pd.DataFrame,
    cal_days: list,
    base_th: dict,
    q: float,
    bias_cap: float | None = None,
) -> dict:
    """用给定交易日计算偏离分位阈值，避免未来日/当日数据泄漏。"""
    th = dict(base_th)
    dev = stock_df.loc[
        stock_df["day"].isin(cal_days) & (stock_df["hm"] >= 935) & (stock_df["hm"] <= 1452),
        "dev",
    ].dropna()
    if len(dev):
        # 85% 极值分位；下限 ±0.6%（保成本），并按 bias_cap 封顶避免低波/异常放宽饿死信号
        buy_val = min(float(dev.quantile(1 - q)), -0.006)
        sell_val = max(float(dev.quantile(q)), 0.006)
        if bias_cap is not None and float(bias_cap) > 0:
            cap = max(float(bias_cap), 0.006)
            buy_val = max(buy_val, -cap)
            sell_val = min(sell_val, cap)
        th["vwap_bias_buy"] = round(buy_val, 4)
        th["vwap_bias_sell"] = round(sell_val, 4)
    return th


def _effective_thresholds(
    stock_df: pd.DataFrame,
    cal_days: list,
    profile: dict,
    cfg: dict,
    q: float,
) -> tuple[dict, float | None, str]:
    """合并偏离分位（含封顶）与按日内振幅分档的 TP/SL（D-011）。"""
    bias_cap = cfg.get("vwap_bias_cap", 0.006)
    th = _bias_thresholds(stock_df, cal_days, profile["historical_thresholds"], q, bias_cap=bias_cap)
    amp_med = _median_amp(stock_df, cal_days)
    auto_tp_sl = bool(profile.get("auto_amp_tp_sl", cfg.get("auto_amp_tp_sl", True)))
    tier = "custom"
    if auto_tp_sl and amp_med is not None:
        if amp_med < 0.03:
            th["target_profit_rate"] = 0.007
            th["hard_stop_loss"] = 0.010
            tier = "low_amp"
        else:
            th["target_profit_rate"] = DEFAULT_THRESHOLDS["target_profit_rate"]
            th["hard_stop_loss"] = DEFAULT_THRESHOLDS["hard_stop_loss"]
            tier = "standard"
    return th, amp_med, tier


def calibrate(cfg: dict, fetch: bool = True, snapshot_loader: overnight.SnapshotLoader | None = None) -> dict:
    """收盘后跑：更新分时库 → 重算每只票的阈值 → 重放算历史胜率 → 写 ai_watch_calib.json。

    阈值窗口和回放窗口必须错开：
        [calib_days 个旧日] [stats_days 个新日]
    总天数不足时，实盘阈值使用最近 calib_days，而统计回放采用逐日滚算前序日阈值
    （walk-forward），防止用今天收盘后的极值倒推今天盘中幽灵信号。
    """
    syms = sorted({s for p in cfg["profiles"] for s in symbols_of(p).values()})
    if fetch:
        print(f"更新分时库：{len(syms)} 个代码（新浪每个约 5 秒）", flush=True)
        update_store(syms)
    calib = json.loads(CALIB_PATH.read_text("utf-8")) if CALIB_PATH.exists() else {}
    q = cfg["bias_quantile"]
    calib_n, stats_n = int(cfg["calib_days"]), int(cfg["stats_days"])
    for p in cfg["profiles"]:
        code = p["stock_code"]
        fr = frames_for(p, calib_n + stats_n, cfg.get("min_bars_per_day", 120))
        if fr is None:
            print(f"{p['stock_name']}：分时库缺数据，跳过")
            continue
        s = fr["stock"]
        a = rules.align(fr["stock"], fr["leader"], fr["etf"], fr["index"])
        all_days = sorted(a["day"].unique())
        if len(all_days) >= calib_n + stats_n:
            cal_days = all_days[-(calib_n + stats_n):-stats_n]
            stat_days = all_days[-stats_n:]
            out_of_sample = True
        else:
            cal_days = all_days[-calib_n:]
            stat_days = all_days[-stats_n:]
            out_of_sample = False
        th, amp_med, tp_sl_tier = _effective_thresholds(s, cal_days, p, cfg, q)
        if out_of_sample or len(all_days) < 4:
            eval_days = stat_days
            events = replay_events(a[a["day"].isin(stat_days)], th, cfg, code=code,
                                   snapshot_loader=snapshot_loader)
        else:
            # 逐日滚动前推：评估第 d 天时只允许使用严格早于 d 的历史日算阈值，消除当天偷看偏差。
            min_prior = 3
            eval_days = []
            events = []
            for d in stat_days:
                prior = [x for x in all_days if x < d][-calib_n:]
                if len(prior) < min_prior:
                    continue
                day_th, _, _ = _effective_thresholds(s, prior, p, cfg, q)
                eval_days.append(d)
                events.extend(replay_events(a[a["day"] == d], day_th, cfg, future_a=a[a["day"] > d],
                                            code=code, snapshot_loader=snapshot_loader))
        if not out_of_sample:
            print(f"{p['stock_name']}：只有 {len(all_days)} 个完整交易日，"
                  f"不够 {calib_n}+{stats_n} 天，采用逐日滚动样本外回放（仍标注 out_of_sample=False）", flush=True)
        n_stat = max(len(eval_days), 1) if eval_days else len(stat_days)
        stats = summarize(events, n_stat)
        total_n = sum(v["n"] for v in stats.values())
        avg_net_limit = (sum(x.get("net_limit", x["net"]) for x in events) / total_n) if total_n else None
        calib[code] = {
            "thresholds": {k: th[k] for k in ("vwap_bias_buy", "vwap_bias_sell", "target_profit_rate", "hard_stop_loss")},
            "amp_median": round(float(amp_med), 4) if amp_med is not None else None,
            "tp_sl_tier": tp_sl_tier,
            "days_thresholds": len(cal_days), "days_stats": len(eval_days) or len(stat_days),
            "days_available": len(all_days), "out_of_sample": out_of_sample,
            "walk_forward": not out_of_sample and len(all_days) >= 4,
            "cost_pct": costs.stress_round_trip_pct(cfg, code=code),
            "cost_limit_pct": costs.round_trip_pct(cfg, slippage=0.0, code=code),
            "small_sample": total_n < 10,
            "weak_reversion": bool(total_n >= 2 and avg_net_limit is not None and avg_net_limit <= 0),
            "stats": stats,
            "updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
    CALIB_PATH.parent.mkdir(parents=True, exist_ok=True)
    CALIB_PATH.write_text(json.dumps(calib, ensure_ascii=False, indent=1, default=str), "utf-8")
    return calib


def ensure_calibrated(cfg: dict, fetch: bool = True, profiles: list[dict] | None = None) -> list[str]:
    """确保自选股及其锚定物已完成本地分时补齐与校准（新增股票上线前先离线校准）。"""
    targets = profiles if profiles is not None else cfg.get("profiles", [])
    disk_calib = json.loads(CALIB_PATH.read_text("utf-8")) if CALIB_PATH.exists() else {}
    need_profiles: list[dict] = []
    missing_syms: set[str] = set()
    for p in targets:
        code = p["stock_code"]
        c = disk_calib.get(code) or p.get("calib") or {}
        th = c.get("thresholds") or {}
        has_calib = (
            "vwap_bias_buy" in th
            and "vwap_bias_sell" in th
            and "tp_sl_tier" in c
            and "cost_limit_pct" in c
        )
        syms = list(symbols_of(p).values())
        empty_syms = [sym for sym in syms if (lambda df: df is None or df.empty)(load_store(sym))]
        if not has_calib or empty_syms:
            need_profiles.append(p)
            if empty_syms:
                missing_syms.update(empty_syms)
    if not need_profiles:
        return []
    if fetch and missing_syms:
        print(f"检测到新增/未校准股票 {[p['stock_code'] for p in need_profiles]}，先离线补齐 {len(missing_syms)} 个标的分时...",
              flush=True)
        update_store(sorted(missing_syms))
    sub_cfg = {**cfg, "profiles": need_profiles}
    calib = calibrate(sub_cfg, fetch=False)
    done: list[str] = []
    for p in need_profiles:
        code = p["stock_code"]
        c = calib.get(code)
        if c:
            p["calib"] = c
            p["historical_thresholds"].update(c.get("thresholds", {}))
            done.append(code)
    return done


def describe(calib: dict, cfg: dict) -> str:
    lines = []
    for p in cfg["profiles"]:
        c = calib.get(p["stock_code"])
        if not c:
            continue
        th = c["thresholds"]
        sample = "样本外" if c.get("out_of_sample") else "样本内（天数不足）"
        amp_txt = f"，振幅中位 {c['amp_median']:.2%}" if c.get("amp_median") is not None else ""
        lim_pct = c.get("cost_limit_pct")
        cost_txt = (
            f"限价成本 {lim_pct:.2%} / 含滑点 {c.get('cost_pct', 0):.2%}"
            if lim_pct is not None else f"成本 {c.get('cost_pct', 0):.2%}"
        )
        warn = " [近期均值回归胜率偏弱，仅作观察]" if c.get("weak_reversion") else ""
        lines.append(f"\n{p['stock_name']}（阈值用 {c['days_thresholds']} 天，胜率用 {c['days_stats']} 天，"
                     f"{sample}{amp_txt}，{cost_txt}）{warn}")
        tp_s = th.get("target_profit_rate")
        sl_s = th.get("hard_stop_loss")
        tp_sl_txt = f"   止盈 +{tp_s:.1%} / 止损 -{sl_s:.1%}" if (tp_s and sl_s) else ""
        lines.append(f"  急跌阈值 偏离均线 <= {th['vwap_bias_buy']:+.2%}   冲高阈值 >= {th['vwap_bias_sell']:+.2%}{tp_sl_txt}")
        for op, s in c["stats"].items():
            if not s["n"]:
                lines.append(f"  {op}：历史 0 次")
                continue
            note = "（样本太少，只作参考）" if s["n"] < 10 else ""
            avg_m = f"，平均 {s['avg_minutes']:.0f} 分钟到止盈" if s["avg_minutes"] else ""
            lim_net = s.get("avg_net_limit")
            net_txt = (
                f"限价净 {lim_net:+.2%} / 含滑点 {s['avg_net']:+.2%}"
                if lim_net is not None else f"平均每次 {s['avg_net']:+.2%}"
            )
            lines.append(f"  {op}：{s['n']} 次，止盈 {s['wins']} 次，胜率 {s['win_rate']:.0%}{avg_m}，"
                         f"{net_txt}，每周 {s['per_week']:.1f} 次{note}")
    return "\n".join(lines)


_TRADE_DAYS_MEMO: tuple[float, set[str], str, str] | None = None


def refresh_trade_calendar(force: bool = False) -> list[str]:
    """启动时更新本地 A 股交易日历缓存（避免盘中/单测频繁联网）。"""
    global _TRADE_DAYS_MEMO
    today = datetime.now().strftime("%Y-%m-%d")
    if not force and TRADE_CAL_PATH.exists():
        try:
            cached = json.loads(TRADE_CAL_PATH.read_text("utf-8"))
            days = cached.get("days") or []
            if days and cached.get("max_date", "") >= today and len(days) > 100:
                return days
        except Exception:
            pass
    import akshare as ak
    df = ak.tool_trade_date_hist_sina()
    days = sorted(str(d)[:10] for d in df["trade_date"].tolist() if d is not None)
    if not days:
        return []
    TRADE_CAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    TRADE_CAL_PATH.write_text(
        json.dumps({"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "min_date": days[0], "max_date": days[-1], "days": days},
                   ensure_ascii=False),
        "utf-8",
    )
    _TRADE_DAYS_MEMO = None
    return days


def is_calendar_open_day(date: str, cal_path: Path | None = None) -> bool | None:
    """查询本地缓存的 A 股交易日历：覆盖该日期则返回 True/False，无缓存或越界返回 None。"""
    global _TRADE_DAYS_MEMO
    path = cal_path or TRADE_CAL_PATH
    if not path.exists():
        return None
    try:
        mtime = path.stat().st_mtime
        if path == TRADE_CAL_PATH and _TRADE_DAYS_MEMO and _TRADE_DAYS_MEMO[0] == mtime:
            _, day_set, min_d, max_d = _TRADE_DAYS_MEMO
        else:
            raw = json.loads(path.read_text("utf-8"))
            days = raw.get("days") or []
            if not days:
                return None
            day_set = set(days)
            min_d = str(raw.get("min_date") or days[0])
            max_d = str(raw.get("max_date") or days[-1])
            if path == TRADE_CAL_PATH:
                _TRADE_DAYS_MEMO = (mtime, day_set, min_d, max_d)
        if date < min_d or date > max_d:
            return None
        return date in day_set
    except Exception:
        return None
