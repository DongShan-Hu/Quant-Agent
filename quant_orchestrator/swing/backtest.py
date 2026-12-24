"""V2.2 全 A 主板（3,100+ 股）严格零前视泄露 + 逐日盯市(MTM) 多策略回测引擎。

V2.2 审计核心修补（消除全部回测水分）：
  1. P0-2 彻底清除 _simulate_exit 前视泄露：
     - 开盘止盈/止损仅用 09:25 已知信息（开盘价 o 与是否一字板），绝不偷看 15:00 收盘价 c；
     - 盘中预挂止盈（h >= tp_px）排在收盘封板检查之前（除非全天一字涨停），绝不用收盘封板跳过已成交限价单；
     - 同日触止盈与止损严格按最坏情况先触止损结算；
  2. P0-2 修复 B_anti_nuke 入场日内顺序模糊：
     - 要求低开 o <= prev_close * 0.955 且盘中触及 limit_px(-7.5%)，不偷看全天 h/c 顺序，避免“高开冲高→尾盘砸跌停”伪撬板；
  3. P0-2 组合模拟升级为真实逐日盯市（Daily MTM）+ 禁止日内资金穿越：
     - 显式维护 cash 与持仓市值，每日先用昨日已回笼现金开早盘新仓，再结算当日到期退出，最后按全部持仓当日真实收盘价逐日盯市计算 equity / max_drawdown / sharpe；尾期强平追加至 equity_curve 末点；
  4. P1 基准本地持久化缓存（data/swing_bench_sz399107.csv），报告显式记录实际使用的基准代码与实盘/回测差异项。
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..watch import costs
from . import indicators, market_data, settings, strategies


def _is_limit_px(px: float, prev_c: float, direction: int) -> bool:
    if prev_c <= 0 or px <= 0:
        return False
    chg = px / prev_c - 1.0
    if direction > 0:
        exact = math.floor(prev_c * 110.0 + 0.5) / 100.0
        return (px >= exact - 0.005 or chg >= 0.0985) if prev_c < 10.0 else (chg >= 0.0975)
    exact = math.floor(prev_c * 90.0 + 0.5) / 100.0
    return (px <= exact + 0.005 or chg <= -0.0985) if prev_c < 10.0 else (chg <= -0.0975)


def _load_benchmarks(data_dir: Path, start_load: str, end_date: str) -> tuple[dict[str, dict[str, dict[str, float]]], dict[str, str]]:
    out: dict[str, dict[str, dict[str, float]]] = {}
    used: dict[str, str] = {}
    for bsym in ("sh000001", "sh000905"):
        fp = data_dir / f"{bsym}.csv"
        if fp.exists():
            bdf = pd.read_csv(fp, usecols=["date", "open", "high", "low", "close", "volume"])
            bdf = bdf[(bdf["date"] >= start_load) & (bdf["date"] <= end_date)].reset_index(drop=True)
            out[bsym] = indicators.prepare_benchmark_map(bdf)
    used["sh"] = "sh000001" if out.get("sh000001") else "none"

    # P1：使用本地持久化合并缓存拉取 sz399107（深证A指），仅覆盖不足时显式标注回退 sh000905
    sz_df = market_data.load_or_fetch_benchmark_kline("sz399107", bars=520)
    if sz_df is not None and not sz_df.empty:
        sub = sz_df[(sz_df["date"] >= start_load) & (sz_df["date"] <= end_date)].reset_index(drop=True)
        if len(sub) >= 200:
            out["sz399107"] = indicators.prepare_benchmark_map(sub)
            used["sz"] = f"sz399107({sub['date'].iloc[0]}~{sub['date'].iloc[-1]})"
        else:
            out["sz399107"] = out.get("sh000905") or out.get("sh000001") or {}
            used["sz"] = "sh000905_fallback(sz399107覆盖不足)"
    else:
        out["sz399107"] = out.get("sh000905") or out.get("sh000001") or {}
        used["sz"] = "sh000905_fallback(离线)"
    return out, used


def _load_mainboard_universe(
    data_dir: Path,
    cfg: dict,
    start_load: str = "2025-03-01",
    end_date: str = "2026-10-30",
    max_stocks: int | None = None,
) -> tuple[dict[str, pd.DataFrame], dict[str, dict[str, Any]], dict[str, str]]:
    bench_maps, bench_used = _load_benchmarks(data_dir, start_load, end_date)
    files = sorted(f for f in data_dir.glob("*.csv") if settings.is_main_board(f.stem))
    if max_stocks:
        files = files[:max_stocks]

    stock_dfs: dict[str, pd.DataFrame] = {}
    day_stats: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "total": 0, "up": 0, "down": 0, "lu": 0, "ld": 0,
        "amt_yi": 0.0, "prev_lu_chgs": [], "severe_sectors": defaultdict(int),
    })
    sector_map = settings.load_sector_map()
    fading_min = int((cfg.get("params") or {}).get("fading_min_stocks", 2))

    for fp in files:
        code = settings.clean_code(fp.stem)
        try:
            df = pd.read_csv(fp, usecols=["date", "open", "high", "low", "close", "volume"])
        except Exception:
            continue
        df = df[(df["date"] >= start_load) & (df["date"] <= end_date)].reset_index(drop=True)
        if len(df) < 70:
            continue
        bm = bench_maps.get("sh000001" if code.startswith("6") else "sz399107")
        ind = indicators.compute_daily_indicators(df, bench_map=bm)
        stock_dfs[code] = ind
        sec = sector_map.get(code, "")

        dates = ind["date"].to_numpy()
        chgs = ind["chg"].to_numpy()
        lus = ind["is_lu"].to_numpy()
        lds = ind["is_ld"].to_numpy()
        amts = ind["amount_yuan"].to_numpy() / 1e8
        d10s = ind["dev_10d"].to_numpy()
        for idx in range(1, len(dates)):
            dt = str(dates[idx])
            c = chgs[idx]
            if np.isnan(c):
                continue
            st = day_stats[dt]
            st["total"] += 1
            if c > 0:
                st["up"] += 1
            elif c < 0:
                st["down"] += 1
            if lus[idx]:
                st["lu"] += 1
            if lds[idx]:
                st["ld"] += 1
            if not np.isnan(amts[idx]):
                st["amt_yi"] += float(amts[idx])
            if lus[idx - 1]:
                st["prev_lu_chgs"].append(float(c))
            if sec and not np.isnan(d10s[idx]) and d10s[idx] >= 0.85:
                st["severe_sectors"][sec] += 1

    market_daily: dict[str, dict[str, Any]] = {}
    consec_bear = 0
    consec_panic = 0
    sz_bm = bench_maps.get("sz399107") or bench_maps.get("sh000905") or {}
    sh_bm = bench_maps.get("sh000001") or {}

    for dt in sorted(day_stats.keys()):
        st = day_stats[dt]
        tot = max(1, st["total"])
        down_ratio = st["down"] / tot
        lu = int(st["lu"])
        ld = int(st["ld"])
        est_all_amt = st["amt_yi"] / 0.65
        plu = st["prev_lu_chgs"]
        plu_avg = float(np.mean(plu)) * 100.0 if plu else 0.0

        sz_row = sz_bm.get(dt) or {}
        sh_row = sh_bm.get(dt) or {}
        sz_above = (sz_row.get("close", 0) >= sz_row.get("ma20", 0)) if sz_row.get("ma20") else True
        sz_slope = float(sz_row.get("ma20_slope") or 0.0)
        sh_above = (sh_row.get("close", 0) >= sh_row.get("ma20", 0)) if sh_row.get("ma20") else True

        is_bear_day = (not sz_above) and (sz_slope < 0) and (plu_avg < -0.5 or ld >= 20 or down_ratio >= 0.72)
        consec_bear = (consec_bear + 1) if is_bear_day else 0
        is_panic_day = (down_ratio >= 0.72 and ld >= 15) or (plu_avg <= -1.0 and ld >= 12)
        consec_panic = (consec_panic + 1) if is_panic_day else 0

        if consec_bear >= 2 or (ld >= 30 and lu <= ld) or (consec_panic >= 3) or (down_ratio >= 0.78 and lu <= max(ld, 12)):
            regime = "FREEZE"
        elif is_panic_day:
            regime = "ICE_PANIC"
        elif (not sz_above) or down_ratio >= 0.65 or (ld >= 20 and lu < ld * 1.5):
            regime = "REDUCE"
        else:
            regime = "PASS"

        fading = {s for s, cnt in st["severe_sectors"].items() if cnt >= fading_min}
        market_daily[dt] = {
            "date": dt, "total": int(tot), "up": int(st["up"]), "down": int(st["down"]),
            "down_ratio": round(down_ratio, 4), "lu": lu, "ld": ld, "plu_avg": round(plu_avg, 2),
            "sz_above_ma20": bool(sz_above), "sh_above_ma20": bool(sh_above),
            "est_all_amt_yi": round(est_all_amt, 1), "regime": regime, "fading_sectors": fading,
        }
    return stock_dfs, market_daily, bench_used


def _simulate_entry_price(cand: dict, bar: dict, prev_close: float, cfg: dict) -> float | None:
    """严格零前视入场模拟：绝不使用当日 high/close 判断是否买到（一字涨跌停跳过）。"""
    o, h, lo = float(bar["open"]), float(bar["high"]), float(bar["low"])
    vol = float(bar.get("volume", 1.0))
    if prev_close <= 0 or o <= 0 or h <= 0 or lo <= 0 or vol <= 0:
        return None
    if (_is_limit_px(o, prev_close, +1) and h == lo) or (_is_limit_px(o, prev_close, -1) and h == lo):
        return None
    strat = cand["strategy"]
    if strat == "A_deep_dip":
        if o / prev_close - 1.0 > float((cfg.get("params") or {}).get("a_max_open_gap", 0.025)):
            return None
        limit_px = round(prev_close * 0.950, 2)
        if lo <= limit_px:
            fill = min(o, limit_px)
            return None if _is_limit_px(fill, prev_close, -1) else fill
        return None
    if strat == "B_anti_nuke":
        # P0-2 修复：不偷看全天 h/lo 顺序！仅当早盘低开 <= -4.5% 且挂单触及 -7.5% 限价成交（防早盘拉高+5%午后砸跌停假撬板）
        if o / prev_close - 1.0 > -0.045:
            return None
        limit_px = round(prev_close * 0.925, 2)
        if lo <= limit_px:
            return min(o, limit_px)
        return None
    if strat == "C_ma_swing":
        if o / prev_close - 1.0 > 0.015:
            return None
        limit_px = round(prev_close * 0.975, 2)
        return min(o, limit_px) if lo <= limit_px else None
    if strat == "D_cycle_rot":
        if o / prev_close - 1.0 > 0.020:
            return None
        limit_px = round(prev_close * (0.985 if cand.get("is_defensive") else 0.975), 2)
        return min(o, limit_px) if lo <= limit_px else None
    return None


def _simulate_exit(rows: list[dict], entry_idx: int, entry_px: float, cand: dict) -> dict[str, Any] | None:
    """P0-2 修复：严格零前视泄露出场模拟（09:25/盘中绝不偷看 15:00 收盘价 c！）。"""
    tp_pct = float(cand.get("tp_pct", 0.075))
    sl_pct = float(cand.get("sl_pct", -0.055))
    max_days = int(cand.get("max_hold_days", 1))
    tp_px = round(entry_px * (1.0 + tp_pct), 2)
    sl_px = round(entry_px * (1.0 + sl_pct), 2)
    n = len(rows)
    if entry_idx + 1 >= n:
        return None
    hold_limit = min(n - 1, entry_idx + max_days)
    for j in range(entry_idx + 1, min(n, entry_idx + 9)):
        bar = rows[j]
        prev_c = float(rows[j - 1]["close"])
        o, h, lo, c = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
        vol = float(bar.get("volume", 1.0))
        if vol <= 0:
            continue
        is_one_word_ld = _is_limit_px(o, prev_c, -1) and h == lo
        if is_one_word_ld:
            continue  # 一字跌停卖不出，强制顺延
        is_one_word_lu = _is_limit_px(o, prev_c, +1) and h == lo

        # 1. 09:25 开盘时刻（仅使用开盘价 o，严禁偷看收盘 c！）
        if o <= sl_px:
            return {"exit_date": bar["date"], "exit_px": o, "reason": "开盘硬止损", "hold_days": j - entry_idx}
        if o >= tp_px and not is_one_word_lu:
            return {"exit_date": bar["date"], "exit_px": o, "reason": "高开止盈", "hold_days": j - entry_idx}

        # 2. 盘中撮合（最坏情况假设：同日同触止损与止盈时，按先触止损结算）
        if lo <= sl_px:
            return {"exit_date": bar["date"], "exit_px": sl_px, "reason": "盘中硬止损", "hold_days": j - entry_idx}
        if h >= tp_px and not is_one_word_lu:
            return {"exit_date": bar["date"], "exit_px": tp_px, "reason": "预挂止盈", "hold_days": j - entry_idx}

        # 3. 15:00 收盘时刻（此时收盘价 c 才真正已知）
        if _is_limit_px(c, prev_c, +1) and j < min(n - 1, entry_idx + 5):
            continue  # 尾盘封死涨停格局至次日
        if j >= hold_limit:
            return {"exit_date": bar["date"], "exit_px": c, "reason": f"T+{j - entry_idx}收盘兑现", "hold_days": j - entry_idx}

    last = rows[min(n - 1, entry_idx + 8)]
    return {"exit_date": last["date"], "exit_px": float(last["close"]), "reason": "尾期强平", "hold_days": min(n - 1, entry_idx + 8) - entry_idx}


def _summarize_trades(trades: list[dict], use_stress_cost: bool = False) -> dict[str, Any]:
    if not trades:
        return {
            "count": 0, "win_rate": 0.0, "avg_net_pct": 0.0, "median_net_pct": 0.0,
            "sum_net_pct": 0.0, "profit_factor": 0.0, "avg_win_pct": 0.0, "avg_loss_pct": 0.0,
            "avg_hold_days": 0.0,
        }
    key = "net_stress_pct" if use_stress_cost else "net_limit_pct"
    vals = [float(t[key]) for t in trades]
    wins = [v for v in vals if v > 0]
    losses = [v for v in vals if v <= 0]
    pos_sum, neg_sum = sum(wins), abs(sum(losses))
    pf = round(pos_sum / neg_sum, 2) if neg_sum > 1e-9 else (99.0 if pos_sum > 0 else 0.0)
    return {
        "count": len(vals),
        "win_rate": round(len(wins) / len(vals) * 100.0, 2),
        "avg_net_pct": round(sum(vals) / len(vals) * 100.0, 3),
        "median_net_pct": round(float(np.median(vals)) * 100.0, 3),
        "sum_net_pct": round(sum(vals) * 100.0, 2),
        "profit_factor": pf,
        "avg_win_pct": round((sum(wins) / len(wins) * 100.0) if wins else 0.0, 2),
        "avg_loss_pct": round((sum(losses) / len(losses) * 100.0) if losses else 0.0, 2),
        "avg_hold_days": round(sum(t["hold_days"] for t in trades) / len(trades), 2),
    }


def _simulate_portfolio(
    trades: list[dict],
    all_dates: list[str],
    close_lookup: dict[tuple[str, str], float],
    cfg: dict,
    use_stress_cost: bool = False,
) -> dict[str, Any]:
    """P0-2 修复：真实每日收盘逐日盯市(Daily MTM) + 禁止当日收盘回笼资金用于当日早盘开仓！"""
    cap = float(cfg.get("account_capital", 200_000.0))
    max_pos = int(cfg.get("max_positions", 3))
    max_sec = int(cfg.get("max_same_sector_pos", 2))
    pos_pct = min(float(cfg.get("max_single_pos_pct", 0.35)), 1.0 / max(1, max_pos))
    ret_key = "net_stress_pct" if use_stress_cost else "net_limit_pct"

    by_entry: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        by_entry[t["entry_date"]].append(t)

    cash = cap
    peak = cap
    max_dd = 0.0
    active: list[dict] = []
    taken: list[dict] = []
    curve: list[dict] = []

    for dt in all_dates:
        # 1. 先按昨日可用现金与已有持仓数执行当日新开仓（彻底杜绝 15:00 收盘卖出资金倒流回 09:35 买入！）
        cands = sorted(by_entry.get(dt, []), key=lambda x: x["quant_score"], reverse=True)
        # 用上一日总权益（当前现金+持仓成本近似）测算单票目标配额，且绝不超过现有 cash
        approx_eq = cash + sum(a["last_mtm"] for a in active)
        for cand in cands:
            if len(active) >= max_pos:
                break
            if any(a["code"] == cand["code"] for a in active):
                continue
            sec = cand.get("sector") or ""
            if sec and sec != "未知板块":
                if sum(1 for a in active if a.get("sector") == sec) >= max_sec:
                    continue
            alloc = min(approx_eq * pos_pct, cash)
            if alloc < 10_000.0:
                continue
            cash -= alloc
            active.append({**cand, "alloc": alloc, "last_mtm": alloc})

        # 2. 结算当日退出仓位（exit_date == dt，已扣真实费用与压力滑点）
        still_active = []
        for pos in active:
            if pos["exit_date"] <= dt:
                proceeds = pos["alloc"] * (1.0 + float(pos[ret_key]))
                cash += proceeds
                taken.append({**pos, "pnl_yuan": round(proceeds - pos["alloc"], 2)})
            else:
                still_active.append(pos)
        active = still_active

        # 3. 每日收盘逐日盯市（MTM）：按每只活跃持仓在 dt 的真实收盘价重估净值与回撤
        mtm_sum = 0.0
        for pos in active:
            c_dt = close_lookup.get((pos["code"], dt))
            if c_dt and c_dt > 0 and float(pos["entry_px"]) > 0:
                pos["last_mtm"] = pos["alloc"] * (c_dt / float(pos["entry_px"]))
            mtm_sum += pos["last_mtm"]

        equity = cash + mtm_sum
        peak = max(peak, equity)
        dd = (equity / peak - 1.0) if peak > 0 else 0.0
        max_dd = min(max_dd, dd)
        curve.append({"date": dt, "equity": round(equity, 2), "dd_pct": round(dd * 100.0, 2)})

    # 尾期未平仓位按末日退出价/盯市价强平并写入曲线末点
    if active:
        for pos in active:
            proceeds = pos["alloc"] * (1.0 + float(pos[ret_key]))
            cash += proceeds
            taken.append({**pos, "pnl_yuan": round(proceeds - pos["alloc"], 2)})
        active = []
        equity = cash
        peak = max(peak, equity)
        dd = (equity / peak - 1.0) if peak > 0 else 0.0
        max_dd = min(max_dd, dd)
        if curve:
            curve[-1] = {"date": curve[-1]["date"], "equity": round(equity, 2), "dd_pct": round(dd * 100.0, 2)}
    else:
        equity = cash

    n_days = max(1, len(all_dates))
    tot_ret = equity / cap - 1.0
    ann_ret = ((1.0 + tot_ret) ** (242.0 / n_days) - 1.0) if (1.0 + tot_ret) > 0 else -1.0
    daily_rets = [curve[i]["equity"] / curve[i - 1]["equity"] - 1.0 for i in range(1, len(curve)) if curve[i - 1]["equity"] > 0]
    sharpe = (float(np.mean(daily_rets)) / float(np.std(daily_rets)) * math.sqrt(242.0)) if (len(daily_rets) > 10 and float(np.std(daily_rets)) > 1e-9) else 0.0

    return {
        "initial_capital": cap,
        "final_equity": round(equity, 2),
        "total_return_pct": round(tot_ret * 100.0, 2),
        "annualized_return_pct": round(ann_ret * 100.0, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "sharpe": round(sharpe, 2),
        "executed_trades": len(taken),
        "trade_stats": _summarize_trades(taken, use_stress_cost=use_stress_cost),
        "equity_curve": curve[::max(1, len(curve) // 60)] + ([curve[-1]] if curve else []),
    }


def run_full_backtest(
    cfg: dict | None = None,
    is_start: str = "2025-07-01",
    is_end: str = "2026-06-30",
    oos_start: str = "2026-07-01",
    oos_end: str = "2026-10-30",
    max_stocks: int | None = None,
    save_cache: bool = True,
) -> dict[str, Any]:
    c = cfg or settings.load()
    t0 = datetime.now()
    stock_dfs, market_daily, bench_used = _load_mainboard_universe(
        settings.QLIB_V4_DIR, c, start_load="2025-03-01", end_date=oos_end, max_stocks=max_stocks
    )
    sector_map = settings.load_sector_map()
    all_dates = sorted(d for d in market_daily if is_start <= d <= oos_end)
    is_dates = [d for d in all_dates if is_start <= d <= is_end]
    oos_dates = [d for d in all_dates if oos_start <= d <= oos_end]

    fee_limit = costs.round_trip_pct(c, slippage=0.0)
    fee_stress = costs.stress_round_trip_pct(c)

    # 预建 (code, date) -> close 快速查找表用于每日 MTM
    close_lookup: dict[tuple[str, str], float] = {}
    all_trades: list[dict] = []
    trades_no_regime: list[dict] = []

    for code, df in stock_dfs.items():
        rows = df.to_dict("records")
        for r in rows:
            dt_r = str(r["date"])
            if is_start <= dt_r <= oos_end:
                close_lookup[(code, dt_r)] = float(r["close"])
        sec = sector_map.get(code, "未知板块")
        n = len(rows)
        for i in range(60, n - 1):
            t_bar = rows[i]
            dt_t = str(t_bar["date"])
            if dt_t < is_start or dt_t > oos_end:
                continue
            prev_bar = rows[i - 1]
            mkt_prev = market_daily.get(str(prev_bar["date"]))
            if not mkt_prev:
                continue

            cand = strategies.evaluate_premarket_candidate(
                prev_bar, code=code, name=code, sector=sec, cfg=c,
                circ_mv_yi=None, news_titles=None,
                regime_state=mkt_prev["regime"],
                fading_sectors=mkt_prev.get("fading_sectors"),
            )
            if cand:
                ep = _simulate_entry_price(cand, t_bar, float(prev_bar["close"]), c)
                if ep is not None:
                    ex = _simulate_exit(rows, i, ep, cand)
                    if ex:
                        gross = ex["exit_px"] / ep - 1.0
                        all_trades.append({
                            "code": code, "sector": sec, "strategy": cand["strategy"],
                            "quant_score": cand["quant_score"], "entry_date": dt_t,
                            "exit_date": ex["exit_date"], "entry_px": round(ep, 2),
                            "exit_px": round(ex["exit_px"], 2), "hold_days": ex["hold_days"],
                            "exit_reason": ex["reason"], "gross_pct": round(gross, 5),
                            "net_limit_pct": round(gross - fee_limit, 5),
                            "net_stress_pct": round(gross - fee_stress, 5),
                            "prev_regime": mkt_prev["regime"],
                            "split": "IS" if dt_t <= is_end else "OOS",
                        })

            if dt_t >= oos_start:
                cand_nr = strategies.evaluate_premarket_candidate(
                    prev_bar, code=code, name=code, sector=sec, cfg=c,
                    circ_mv_yi=None, news_titles=None, regime_state="PASS", fading_sectors=None,
                )
                if cand_nr:
                    ep2 = _simulate_entry_price(cand_nr, t_bar, float(prev_bar["close"]), c)
                    if ep2 is not None:
                        ex2 = _simulate_exit(rows, i, ep2, cand_nr)
                        if ex2:
                            g2 = ex2["exit_px"] / ep2 - 1.0
                            trades_no_regime.append({
                                "code": code, "sector": sec, "strategy": cand_nr["strategy"],
                                "quant_score": cand_nr["quant_score"], "entry_date": dt_t,
                                "exit_date": ex2["exit_date"], "entry_px": round(ep2, 2),
                                "exit_px": round(ex2["exit_px"], 2), "hold_days": ex2["hold_days"],
                                "exit_reason": ex2["reason"], "gross_pct": round(g2, 5),
                                "net_limit_pct": round(g2 - fee_limit, 5),
                                "net_stress_pct": round(g2 - fee_stress, 5),
                                "prev_regime": "PASS", "split": "OOS",
                            })

    def _split_report(trade_list: list[dict], dates_sub: list[str], split_name: str) -> dict[str, Any]:
        sub = [t for t in trade_list if t["split"] == split_name]
        by_strat = {}
        for sk in ("A_deep_dip", "B_anti_nuke", "C_ma_swing", "D_cycle_rot"):
            st_trades = [t for t in sub if t["strategy"] == sk]
            by_strat[sk] = {
                "label": strategies.STRATEGY_LABELS[sk],
                "limit": _summarize_trades(st_trades, use_stress_cost=False),
                "stress": _summarize_trades(st_trades, use_stress_cost=True),
            }
        by_regime = {}
        for rg in ("PASS", "REDUCE", "ICE_PANIC", "FREEZE"):
            rg_trades = [t for t in sub if t["prev_regime"] == rg]
            by_regime[rg] = _summarize_trades(rg_trades, use_stress_cost=False)
        return {
            "date_range": f"{dates_sub[0]} ~ {dates_sub[-1]}" if dates_sub else "",
            "trading_days": len(dates_sub),
            "regime_days": {r: sum(1 for d in dates_sub if market_daily[d]["regime"] == r) for r in ("PASS", "REDUCE", "ICE_PANIC", "FREEZE")},
            "signal_level_limit": _summarize_trades(sub, use_stress_cost=False),
            "signal_level_stress": _summarize_trades(sub, use_stress_cost=True),
            "portfolio_limit": _simulate_portfolio(sub, dates_sub, close_lookup, c, use_stress_cost=False),
            "portfolio_stress": _simulate_portfolio(sub, dates_sub, close_lookup, c, use_stress_cost=True),
            "by_strategy": by_strat,
            "by_regime": by_regime,
        }

    report = {
        "version": "V2.2-ZeroLookahead-MTM",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_sec": round((datetime.now() - t0).total_seconds(), 2),
        "universe_stocks": len(stock_dfs),
        "benchmarks_used": bench_used,
        "cost_model": {
            "assumed_notional": float(c.get("assumed_notional", 60_000.0)),
            "limit_round_trip_pct": round(fee_limit * 100.0, 4),
            "stress_round_trip_pct": round(fee_stress * 100.0, 4),
        },
        "regime_distribution": {
            r: sum(1 for d in all_dates if market_daily[d]["regime"] == r)
            for r in ("PASS", "REDUCE", "ICE_PANIC", "FREEZE")
        },
        "IS": _split_report(all_trades, is_dates, "IS"),
        "OOS": _split_report(all_trades, oos_dates, "OOS"),
        "ablation_no_regime_OOS": {
            "signal_level_limit": _summarize_trades(trades_no_regime, False),
            "portfolio_limit": _simulate_portfolio(trades_no_regime, oos_dates, close_lookup, c, False),
        },
        "caveats": [
            "V2.2 已彻底清除 _simulate_exit 偷看收盘价前视泄露与 B_anti_nuke 全天高低顺序模糊，并启用每日收盘逐日盯市(MTM)与禁止同日收盘回笼资金早盘复用；",
            "实盘 vs 日线回测差异：实盘额外含盘中 VWAP/银行抽血实时门禁、09:45/13:15 盘中出场、历史流通市值弹性分、盘中吃单金额/锚点共振及 AI 公告排雷；",
            "同日同时触及止盈止损严格按最坏情况先触止损结算，一字涨停跳过买、一字跌停顺延卖。",
        ],
    }
    if save_cache:
        settings.SWING_BACKTEST_CACHE.parent.mkdir(parents=True, exist_ok=True)
        settings.SWING_BACKTEST_CACHE.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return report
