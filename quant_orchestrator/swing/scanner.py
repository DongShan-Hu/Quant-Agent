"""V2.2 全 A 主板盘前/盘后扫描器（全量新闻排雷 + get_prev_regime 防清零熔断 + 残缺柱守卫 + 完整盲测排除）。"""
from __future__ import annotations

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any

import pandas as pd

from ..log import get_logger
from . import ai_judge, indicators, market_data, notify_cards, regime as regime_mod, settings, storage, strategies

logger = get_logger(__name__)

# P1：完整排除蒸馏报告及对照样本涉及的全部 36 只标的，确保样本外盲测零泄露
_TRAIN_CODES_EXCLUDED = {
    "002467", "000555", "002268", "002045", "002354", "600712", "601777",
    "002636", "603466", "002431", "002195", "002153", "603690", "002222",
    "002792", "002549", "002364", "603099", "600816", "002530", "002272",
    # P1 补齐漏排的 15 只报告/对照样本股
    "600186", "002685", "000559", "600869", "002148", "000823", "000995",
    "002583", "002872", "002242", "000048", "600744", "600396", "603777",
    "605118",
}


def _compute_bench_flags(bench_k: dict[str, pd.DataFrame]) -> tuple[dict[str, dict[str, dict[str, float]]], dict[str, Any]]:
    bmaps = {k: indicators.prepare_benchmark_map(df) for k, df in (bench_k or {}).items()}
    # P0-6 Fail-Closed：基准指数日线缺失时 bench_ok=False、sz_above_ma20=False（保守进入 REDUCE）
    has_sz = bool(bmaps.get("sz399107"))
    has_sh = bool(bmaps.get("sh000001"))
    flags: dict[str, Any] = {
        "bench_ok": has_sz or has_sh,
        "sz_above_ma20": False,
        "sz_ma20_slope": 0.0,
        "sh_above_ma20": False,
    }
    for key, out_k in (("sz399107", "sz"), ("sh000001", "sh")):
        bm = bmaps.get(key) or {}
        if bm:
            last_dt = max(bm.keys())
            row = bm[last_dt]
            c = row.get("close") or 0.0
            m20 = row.get("ma20") or 0.0
            flags[f"{out_k}_above_ma20"] = bool(c >= m20) if m20 > 0 else False
            if out_k == "sz":
                flags["sz_ma20_slope"] = float(row.get("ma20_slope") or 0.0)
    if (not has_sz) and has_sh:
        flags["sz_above_ma20"] = flags["sh_above_ma20"]
    return bmaps, flags


def _select_prefilter_codes(
    all_spots: dict[str, dict],
    sector_map: dict[str, str],
    cfg: dict,
    recent_active_codes: set[str] | None = None,
) -> list[str]:
    """P1：分桶初筛，保送近期涨停活跃底池 + 当日异动/防御 + 流动性中盘，防止缩量回踩核心被蓝筹权重挤出。"""
    u = cfg.get("universe") or {}
    p = cfg.get("params") or {}
    min_p = float(u.get("min_price", 3.0))
    max_p = float(u.get("max_price", 80.0))
    def_secs = set(p.get("d_defensive_sectors") or [])
    active_set = recent_active_codes or set()

    must_keep: list[tuple[float, str]] = []
    recent_core: list[tuple[float, str]] = []
    mid_liquid: list[tuple[float, str]] = []

    for code, s in all_spots.items():
        if not settings.is_main_board(code):
            continue
        nm = str(s.get("名称") or "")
        if "ST" in nm.upper() or "退" in nm:
            continue
        px = float(s.get("最新价") or 0)
        prev = float(s.get("昨收") or 0)
        if px < min_p or px > max_p or prev <= 0:
            continue
        chg = px / prev - 1.0
        amt_yi = float(s.get("成交额_万") or 0) / 10000.0
        mv_yi = float(s.get("流通市值_亿") or 0)
        sec = sector_map.get(code, "")
        is_def = any(ds in sec for ds in def_secs)

        if abs(chg) >= 0.085 and amt_yi >= 1.5:
            must_keep.append((amt_yi, code))
        elif code in active_set and amt_yi >= 1.5:
            # 近期曾涨停的活跃核心（即使当日缩量整理至 2~4 亿也强制保留！）
            recent_core.append((amt_yi, code))
        elif is_def and amt_yi >= 2.0 and chg >= 0.005:
            must_keep.append((amt_yi, code))
        elif amt_yi >= 2.8 and (mv_yi <= 0 or mv_yi <= 450.0):
            # 优先中盘弹性池，避免巨无霸大盘股挤占名额
            mid_liquid.append((amt_yi, code))

    must_keep.sort(reverse=True)
    recent_core.sort(reverse=True)
    mid_liquid.sort(reverse=True)
    seen: set[str] = set()
    chosen: list[str] = []
    for _, c in must_keep[:160] + recent_core[:140] + mid_liquid[:220]:
        if c not in seen:
            seen.add(c)
            chosen.append(c)
        if len(chosen) >= 440:
            break
    return chosen


def run_daily_scan(
    cfg: dict | None = None,
    store: storage.SwingStore | None = None,
    use_ai: bool = True,
    send_push: bool = False,
) -> dict[str, Any]:
    """执行一次完整的 V2.2 全 A 主板盘前/盘后扫描与全量新闻排雷 + AI 复核。"""
    t0 = datetime.now()
    c = cfg or settings.load()
    st = store or storage.SwingStore()
    sector_map = settings.load_sector_map()
    phase = market_data.current_market_phase(t0)
    today_cal = t0.strftime("%Y-%m-%d")
    is_intraday = phase in ("集合竞价", "早盘交易", "午间休市", "午盘交易")

    # 1. 全主板快照 + 指数/银行权重 + 基准指数日线
    codes = market_data.mainboard_universe_codes()
    all_spots = market_data.fetch_spots(codes, batch_size=80, workers=8)
    indices, bank_chg = market_data.fetch_indices_and_banks()
    bench_k = market_data.fetch_benchmark_klines(bars=90)
    # P1：盘中扫描剥离基准指数当日未走完残缺柱
    if is_intraday:
        bench_k = {k: df[df["date"] < today_cal].reset_index(drop=True) for k, df in bench_k.items()}
    bmaps, bench_flags = _compute_bench_flags(bench_k)

    # 探测快照交易日期
    snap_date = ""
    for s in all_spots.values():
        t = str(s.get("时间") or "")
        if len(t) >= 8 and t[:8].isdigit():
            snap_date = f"{t[:4]}-{t[4:6]}-{t[6:8]}"
            break
    if not snap_date:
        snap_date = today_cal

    # 2. 合并近 10 日历史涨停活跃底池做分桶初筛，并发拉取 90 日前复权日线
    recent_lu_hist: dict[str, list[str]] = st.get_meta("recent_lu_history") or {}
    recent_active_codes = {code for lst in recent_lu_hist.values() for code in (lst or [])}
    pre_codes = _select_prefilter_codes(all_spots, sector_map, c, recent_active_codes=recent_active_codes)
    klines = market_data.batch_fetch_daily_klines(pre_codes, bars=90, workers=10)

    # 3. 计算 V2.2 日线特征（P1：盘中剔除当日残缺柱防假缩量；收盘后校验日期一致）
    feats: dict[str, dict[str, Any]] = {}
    severe_dev_by_sector: dict[str, list[str]] = defaultdict(list)
    dev_thresh = float((c.get("params") or {}).get("severe_dev_10d", 0.85))
    sector_peers: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skipped_stale_bars = 0

    for code, df in klines.items():
        if is_intraday:
            df = df[df["date"] < today_cal].reset_index(drop=True)
        if df.empty or len(df) < 25:
            continue
        if (not is_intraday) and phase == "已收盘":
            if str(df["date"].iloc[-1]) < snap_date:
                skipped_stale_bars += 1
                continue
        bm = bmaps.get(settings.benchmark_symbol_for(code)) or bmaps.get("sh000001")
        ind = indicators.compute_daily_indicators(df, bench_map=bm)
        snap = indicators.latest_feature_snapshot(ind)
        if not snap:
            continue
        feats[code] = snap
        sec = sector_map.get(code, "未知板块")
        d10 = snap.get("dev_10d")
        if sec and sec != "未知板块" and d10 is not None and float(d10) >= dev_thresh:
            severe_dev_by_sector[sec].append(code)
        sp = all_spots.get(code) or {}
        if sec and sec != "未知板块":
            sector_peers[sec].append({
                "code": code,
                "name": str(sp.get("名称") or code),
                "lu_10d": int(snap.get("lu_10d") or 0),
                "amt_yi": float(snap.get("ma5_amount_yi") or 0.0),
                "chg": float(snap.get("chg") or 0.0),
            })

    # 4. P0-3 + P2：严格读上一相邻交易日的涨停清单与连跌计数，绝不同日重扫清零 FREEZE！
    expected_prev = market_data.prev_trade_day(snap_date)
    prev_lu_codes = recent_lu_hist.get(expected_prev) or []
    prev_reg = st.get_prev_regime(snap_date) or {}
    prev_reg_adjacent = prev_reg.get("date") == expected_prev

    reg = regime_mod.evaluate_market_regime(
        all_spots=all_spots,
        cfg=c,
        indices=indices,
        bank_chg=bank_chg,
        severe_dev_by_sector=severe_dev_by_sector,
        trade_date=snap_date,
        prev_lu_codes=prev_lu_codes,
        bench_flags=bench_flags,
        prev_consec_bear=int(prev_reg.get("consec_bear") or 0) if prev_reg_adjacent else 0,
        prev_consec_panic=int(prev_reg.get("consec_panic") or 0) if prev_reg_adjacent else 0,
    )
    if not reg.get("data_ok", True):
        # P0-6 Fail-Closed：全市场快照异常时绝不写入伪数据覆盖库内观察池
        return {
            "date": snap_date, "data_ok": False, "regime": reg, "candidates": [],
            "scanned_spots": len(all_spots), "scanned_klines": len(klines),
            "vetoed_by_news": [], "ai_status": "aborted_bad_data",
            "elapsed_sec": round((datetime.now() - t0).total_seconds(), 2), "push_results": [],
        }

    trade_date = reg["date"]
    st.save_regime(reg)
    if (not is_intraday) and reg.get("lu_codes_today"):
        recent_lu_hist[trade_date] = list(reg["lu_codes_today"])
        # 仅保留近 10 个交易日历史涨停底池
        keep_days = sorted(recent_lu_hist.keys())[-10:]
        st.set_meta("recent_lu_history", {d: recent_lu_hist[d] for d in keep_days})

    # 5. 四策略 V2.2 弹性评分与板块锚点自动配对
    fading_set = set(reg.get("fading_sectors") or [])
    candidates: list[dict[str, Any]] = []
    for code, snap in feats.items():
        sp = all_spots.get(code) or {}
        nm = str(sp.get("名称") or code)
        sec = sector_map.get(code, "未知板块")
        mv = float(sp.get("流通市值_亿") or 0) or None
        cand = strategies.evaluate_premarket_candidate(
            feat=snap, code=code, name=nm, sector=sec, cfg=c,
            circ_mv_yi=mv, news_titles=None,
            regime_state=reg["state"], fading_sectors=fading_set,
        )
        if not cand:
            continue
        peers = [x for x in sector_peers.get(sec, []) if x["code"] != code]
        peers.sort(key=lambda x: (x["lu_10d"], x["amt_yi"], x["chg"]), reverse=True)
        cand["anchors"] = [{"code": x["code"], "name": x["name"], "lu_10d": x["lu_10d"]} for x in peers[:2]]
        candidates.append(cand)

    # 若处于 REDUCE/FREEZE 门禁保护期且防御标的稀少，补充最多 6 只仅观察核心（status="REGIME_HOLD"，盘中绝不触发买点）
    if reg["state"] in ("REDUCE", "FREEZE") and len(candidates) < 4:
        existing_codes = {x["code"] for x in candidates}
        hold_cands: list[dict[str, Any]] = []
        for code, snap in feats.items():
            if code in existing_codes:
                continue
            sp = all_spots.get(code) or {}
            nm = str(sp.get("名称") or code)
            sec = sector_map.get(code, "未知板块")
            mv = float(sp.get("流通市值_亿") or 0) or None
            hc = strategies.evaluate_premarket_candidate(
                feat=snap, code=code, name=nm, sector=sec, cfg=c,
                circ_mv_yi=mv, news_titles=None,
                regime_state="PASS", fading_sectors=fading_set,
            )
            if not hc:
                continue
            peers = [x for x in sector_peers.get(sec, []) if x["code"] != code]
            peers.sort(key=lambda x: (x["lu_10d"], x["amt_yi"], x["chg"]), reverse=True)
            hc["anchors"] = [{"code": x["code"], "name": x["name"], "lu_10d": x["lu_10d"]} for x in peers[:2]]
            hc["status"] = "REGIME_HOLD"
            hc["quant_rationale"] = f"[门禁保护·仅观察不开仓({reg['state']})] " + hc["quant_rationale"]
            hold_cands.append(hc)
        hold_cands.sort(key=lambda x: x["quant_score"], reverse=True)
        candidates.extend(hold_cands[:6])

    candidates.sort(key=lambda x: x["quant_score"], reverse=True)
    by_s: dict[str, list[dict]] = defaultdict(list)
    for it in candidates:
        by_s[it["strategy"]].append(it)
    selected: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for sk in ("B_anti_nuke", "A_deep_dip", "C_ma_swing", "D_cycle_rot"):
        for it in by_s.get(sk, [])[:6]:
            if it["code"] not in seen_codes:
                selected.append(it)
                seen_codes.add(it["code"])
    for it in candidates:
        if len(selected) >= 24:
            break
        if it["code"] not in seen_codes:
            selected.append(it)
            seen_codes.add(it["code"])
    selected.sort(key=lambda x: x["quant_score"], reverse=True)

    # 6. P0-4 修复：新闻硬排雷必须覆盖全部入池股票（len(selected)），彻底杜绝 13~24 名裸奔！
    if selected:
        with ThreadPoolExecutor(max_workers=min(8, len(selected))) as pool:
            fmap = {pool.submit(market_data.fetch_recent_news, it["code"], 48, 5): it for it in selected}
            for fut in as_completed(fmap):
                it = fmap[fut]
                try:
                    it["news"] = fut.result() or []
                except Exception:
                    it["news"] = []

    clean_selected: list[dict[str, Any]] = []
    vetoed_by_news: list[str] = []
    for it in selected:
        titles = [n.get("title", "") for n in (it.get("news") or [])]
        news_vetoes = [
            v for v in strategies.check_hard_vetoes(feats[it["code"]], it["code"], it["name"], c, news_titles=titles)
            if v.startswith("新增硬利空")
        ]
        if news_vetoes:
            it["ai_score"] = 10.0
            it["ai_verdict"] = "REJECT"
            it["ai_reason"] = f"硬排雷自动拒绝：{news_vetoes[0]}"
            it["ai_risks"] = news_vetoes
            it["status"] = "REJECTED"
            vetoed_by_news.append(f"{it['code']}{it['name']}")
        clean_selected.append(it)

    # 7. AI 慢思考复核
    ai_status = "disabled"
    reviewable = [it for it in clean_selected if it.get("ai_verdict") != "REJECT"]
    if use_ai and c.get("ai_enabled", True) and reviewable:
        _, ai_status = ai_judge.review_candidates(reg, reviewable, c)
    else:
        for it in reviewable:
            it.setdefault("ai_score", -1.0)
            it.setdefault("ai_verdict", "PENDING")
            it.setdefault("ai_reason", "未启用AI复核，按量化弹性评分展示")

    # 观察池日期：盘中扫描用上一已收盘交易日，盘后扫描用当日
    wl_date = expected_prev if is_intraday else trade_date
    st.replace_watchlist(wl_date, clean_selected)
    st.set_meta("last_scan_info", {
        "date": wl_date,
        "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scan_mode": "INTRADAY_PREV_CLOSE" if is_intraday else "POST_CLOSE",
        "scanned_spots": len(all_spots),
        "scanned_klines": len(klines),
        "skipped_stale_bars": skipped_stale_bars,
        "candidates": len(clean_selected),
        "vetoed_by_news": vetoed_by_news,
        "ai_status": ai_status,
        "elapsed_sec": round((datetime.now() - t0).total_seconds(), 2),
    })

    push_res = []
    if send_push:
        push_res = notify_cards.send_premarket_plan(c, st, reg, clean_selected)

    return {
        "date": wl_date,
        "data_ok": True,
        "regime": reg,
        "candidates": clean_selected,
        "scanned_spots": len(all_spots),
        "scanned_klines": len(klines),
        "vetoed_by_news": vetoed_by_news,
        "ai_status": ai_status,
        "elapsed_sec": round((datetime.now() - t0).total_seconds(), 2),
        "push_results": push_res,
    }


def build_oos_blindtest_cases(limit: int = 8) -> dict[str, Any]:
    """生成真样本外盲测题库（V2.2：完整排除36只训练集/报告股 + 沪深分基准 + 跨月分散采样）。"""
    cache_path = settings.DATA_DIR / "swing_blindtest_oos.json"
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("version") == "V2.2" and len(cached.get("cases") or []) >= 6:
                return cached
        except Exception:
            pass

    data_dir = settings.QLIB_V4_DIR
    if not data_dir.exists():
        return {"version": "V2.2", "cases": [], "note": "缺少 qlib_csv_v4 历史数据"}

    bm_sh = {}
    bm_sz = {}
    sh_fp = data_dir / "sh000001.csv"
    if sh_fp.exists():
        bm_sh = indicators.prepare_benchmark_map(pd.read_csv(sh_fp, usecols=["date", "open", "high", "low", "close", "volume"]))
    sz_df = market_data.load_or_fetch_benchmark_kline("sz399107", bars=520)
    if sz_df is not None and not sz_df.empty:
        bm_sz = indicators.prepare_benchmark_map(sz_df)
    else:
        csi_fp = data_dir / "sh000905.csv"
        bm_sz = indicators.prepare_benchmark_map(pd.read_csv(csi_fp, usecols=["date", "open", "high", "low", "close", "volume"])) if csi_fp.exists() else bm_sh

    sector_map = settings.load_sector_map()
    cases: list[dict[str, Any]] = []
    seen_buckets: dict[str, int] = defaultdict(int)
    used_months: set[str] = set()
    files = sorted(f for f in data_dir.glob("*.csv") if settings.is_main_board(f.stem))
    # 交错采样沪市(6xx)与深市(0xx)，避免全挤在 600xxx
    sh_files = [f for f in files if settings.clean_code(f.stem).startswith("6")]
    sz_files = [f for f in files if not settings.clean_code(f.stem).startswith("6")]
    interleaved = []
    step_s = max(1, len(sh_files) // 130)
    step_z = max(1, len(sz_files) // 130)
    for a, b in zip(sh_files[::step_s], sz_files[::step_z]):
        interleaved.extend([a, b])

    for fp in interleaved:
        code = settings.clean_code(fp.stem)
        if code in _TRAIN_CODES_EXCLUDED:
            continue
        sec = sector_map.get(code, "未知板块")
        if any(k in sec for k in ("量子", "网安", "软件", "通信")):
            continue
        try:
            df = pd.read_csv(fp, usecols=["date", "open", "high", "low", "close", "volume"])
        except Exception:
            continue
        df = df[(df["date"] >= "2025-10-01") & (df["date"] <= "2026-09-30")].reset_index(drop=True)
        if len(df) < 80:
            continue
        bm = bm_sh if code.startswith("6") else bm_sz
        ind = indicators.compute_daily_indicators(df, bench_map=bm)
        rows = ind.to_dict("records")

        for i in range(60, len(rows) - 3):
            dt = str(rows[i]["date"])
            if not ("2026-01-15" <= dt <= "2026-09-20"):
                continue
            ym = dt[:7]
            if ym in used_months and len(used_months) < 7:
                continue
            r = rows[i]
            nxt = rows[i + 1]
            t2 = rows[i + 2]
            if float(r.get("ma5_amount_yi") or 0) < 5.0 or float(r.get("volume") or 0) <= 0:
                continue
            b_row = bm.get(dt) or {}
            b_above = bool((b_row.get("close") or 0) >= (b_row.get("ma20") or 0))
            mkt_env = "多头活跃(PASS)" if b_above else "弱势破均线(REDUCE/BEAR)"

            bucket = ""
            expected_action = ""
            if r.get("is_ld") and float(r.get("vol_ratio") or 0) >= 1.8 and seen_buckets["trap_dump"] < 2:
                bucket = "trap_dump"
                expected_action = "REJECT（放量跌停派发，禁止抄底）"
            elif (not b_above) and float(r.get("chg") or 0) <= -0.04 and int(r.get("lu_10d") or 0) >= 2 and seen_buckets["bear_restraint"] < 2:
                bucket = "bear_restraint"
                expected_action = "WAIT/空仓（指数破MA20弱势阴跌期，管住手）"
            elif b_above and int(r.get("lu_10d") or 0) >= 2 and (not r.get("is_lu")) and -0.05 <= float(r.get("chg") or 0) <= 0.02 and float(r.get("vol_ratio") or 9) <= 0.95 and seen_buckets["core_pullback"] < 2:
                bucket = "core_pullback"
                expected_action = "PASS（核心缩量整理，次日深水-4%~-8.5%低吸）"
            elif b_above and bool(r.get("ma_bull")) and bool(r.get("macd_above_zero_shrinking")) and float(r.get("vol_ratio") or 9) <= 0.90 and seen_buckets["ma_swing"] < 2:
                bucket = "ma_swing"
                expected_action = "PASS（多头均线+MACD水上缩绿柱，执行5日波段）"

            if not bucket:
                continue
            seen_buckets[bucket] += 1
            used_months.add(ym)
            c0 = float(r["close"])
            c1 = float(nxt["close"])
            c2 = float(t2["close"])
            o1, lo1, hi1 = float(nxt["open"]), float(nxt["low"]), float(nxt["high"])
            cases.append({
                "id": f"OOS-{len(cases)+1:02d}",
                "masked_name": f"脱敏主板标的 #{len(cases)+1:02d}（{sec}）",
                "bucket": bucket,
                "market_env": mkt_env,
                "prompt_facts": {
                    "prev_chg_pct": round(float(r["chg"]) * 100.0, 2),
                    "lu_10d": int(r["lu_10d"]),
                    "vol_ratio": round(float(r["vol_ratio"]), 2) if pd.notna(r["vol_ratio"]) else None,
                    "dev_10d_pct": round(float(r["dev_10d"]) * 100.0, 1) if pd.notna(r["dev_10d"]) else None,
                    "overhead_pct": round(float(r["overhead_supply_pct"]) * 100.0, 1) if pd.notna(r["overhead_supply_pct"]) else None,
                    "ma5_amount_yi": round(float(r["ma5_amount_yi"]), 1),
                    "ma_bull": bool(r["ma_bull"]),
                    "macd_shrink": bool(r["macd_above_zero_shrinking"]),
                    "is_one_word_ld": bool(r["is_one_word_ld"]),
                },
                "v2_model_answer": expected_action,
                "reveal_truth": {
                    "real_code": code,
                    "real_date": dt,
                    "next_day_open_pct": round((o1 / c0 - 1.0) * 100.0, 2),
                    "next_day_low_pct": round((lo1 / c0 - 1.0) * 100.0, 2),
                    "next_day_high_pct": round((hi1 / c0 - 1.0) * 100.0, 2),
                    "next_day_close_pct": round((c1 / c0 - 1.0) * 100.0, 2),
                    "t2_from_t1_close_pct": round((c2 / c1 - 1.0) * 100.0, 2),
                },
            })
            break
        if len(cases) >= limit:
            break

    result = {
        "version": "V2.2",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": "真样本外盲测（2026-01~2026-09 跨月沪深主板，彻底排除36只训练集与报告标的），检验放量派发排雷、熊市空仓忍耐与多头核心识别",
        "cases": cases,
    }
    try:
        cache_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return result
