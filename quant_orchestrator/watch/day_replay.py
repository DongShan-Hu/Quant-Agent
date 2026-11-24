"""只读历史交易日工作台回看数据构造（不修改实盘引擎内存状态或数据库）。"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
import sqlite3
import threading

import pandas as pd

from ..log import get_logger
from . import costs, exit_rules, history, indicators, journal, live_journal, llm, notify, rules, settings
from .engine import _auction_chart_point, _chart_points, _default_shares, _hm_ts, _num, _pct, _time_phase
from .feed import tsym
from .settings import symbols_of

logger = get_logger(__name__)

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_PARQUET_CACHE_MAX = 64
_CACHE_LOCK = threading.Lock()
_PARQUET_CACHE: OrderedDict[str, tuple[int, int, pd.DataFrame]] = OrderedDict()


def weekday_zh(date_str: str) -> str:
    """将 YYYY-MM-DD 转为中文星期缩写（周一..周日）。"""
    try:
        dt = datetime.strptime(str(date_str).strip(), "%Y-%m-%d")
        return _WEEKDAYS_ZH[dt.weekday()]
    except (TypeError, ValueError):
        return ""


def _validate_date(date_str: str) -> str:
    val = str(date_str or "").strip()
    try:
        datetime.strptime(val, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("date 必须是 YYYY-MM-DD") from exc
    return val


def _load_store_cached(symbol: str) -> pd.DataFrame | None:
    """按文件 (path, mtime_ns, size) 有界缓存读取 parquet；动态读取 history.STORE 以兼容测试注入。"""
    path = history.STORE / f"{tsym(symbol)}.parquet"
    key = str(path)
    try:
        st = path.stat()
    except OSError:
        with _CACHE_LOCK:
            _PARQUET_CACHE.pop(key, None)
        return None
    sig = (int(st.st_mtime_ns), int(st.st_size))
    with _CACHE_LOCK:
        cached = _PARQUET_CACHE.get(key)
        if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
            _PARQUET_CACHE.move_to_end(key)
            return cached[2]
    try:
        df = pd.read_parquet(path)
    except Exception as exc:
        logger.debug("历史回看读取分时库跳过 %s: %s", symbol, exc)
        return None
    with _CACHE_LOCK:
        _PARQUET_CACHE[key] = (sig[0], sig[1], df)
        _PARQUET_CACHE.move_to_end(key)
        while len(_PARQUET_CACHE) > _PARQUET_CACHE_MAX:
            _PARQUET_CACHE.popitem(last=False)
    return df


def _merge_replay_auction_points(base_chart: list[dict], auc_rows: list[dict], date_str: str) -> list[dict]:
    """合并 SQLite 记录的早盘竞价点（若主曲线早于 15:00 结束则顺带补尾盘竞价点）。"""
    if not auc_rows or not date_str:
        return list(base_chart)
    by_t = {int(pt["t"]): pt for pt in base_chart}
    ts_1500 = _hm_ts(date_str, 1500)
    allow_close = not base_chart or int(base_chart[-1]["t"]) < ts_1500
    prev_chg: float | None = None
    for row in sorted(auc_rows, key=lambda r: int(r["hm"])):
        hm_val = int(row["hm"])
        ph = row.get("phase") or _time_phase(hm_val)
        if ph == "close" and not allow_close:
            continue
        t_sec = _hm_ts(date_str, hm_val)
        if t_sec in by_t:
            prev_chg = by_t[t_sec].get("chg")
            continue
        pt = _auction_chart_point(date_str, row, prev_chg=prev_chg)
        by_t[t_sec] = pt
        if pt.get("chg") is not None:
            prev_chg = float(pt["chg"])
    return [by_t[t] for t in sorted(by_t)]


def available_days(cfg: dict, db: sqlite3.Connection, live_date: str | None = None) -> list[dict]:
    """聚合本地分时库与 SQLite 中可供整日只读回看的历史交易日（按日期倒序）。"""
    profiles = list(cfg.get("profiles") or [])
    minute_counts: dict[str, int] = {}
    for p in profiles:
        code = p.get("stock_code")
        if not code:
            continue
        df = _load_store_cached(code)
        if df is None or df.empty or "datetime" not in df:
            continue
        for d in pd.to_datetime(df["datetime"]).dt.strftime("%Y-%m-%d").unique():
            d_str = str(d)
            if len(d_str) == 10:
                minute_counts[d_str] = minute_counts.get(d_str, 0) + 1

    sig_map: dict[str, dict] = {}
    sig_by_code: dict[str, dict[str, dict]] = {}
    shadow_map: dict[str, dict] = {}
    auc_dates: set[str] = set()
    with journal.LOCK:
        for r in db.execute(
            "SELECT date, COUNT(*) AS n, COALESCE(SUM(approved), 0) AS approved, "
            "COALESCE(SUM(CASE WHEN fill_price IS NOT NULL THEN 1 ELSE 0 END), 0) AS filled "
            "FROM signals WHERE date <> '' GROUP BY date"
        ):
            sig_map[str(r["date"])] = {
                "n": int(r["n"] or 0),
                "approved": int(r["approved"] or 0),
                "filled": int(r["filled"] or 0),
            }
        for r in db.execute(
            "SELECT date, code, op, COUNT(*) AS n, COALESCE(SUM(approved), 0) AS approved "
            "FROM signals WHERE date <> '' AND code <> '' GROUP BY date, code, op"
        ):
            d_k = str(r["date"])
            c_k = str(r["code"])
            op_k = str(r["op"] or "").strip()
            entry = sig_by_code.setdefault(d_k, {}).setdefault(c_k, {"signals": 0, "ops": []})
            entry["signals"] += int(r["n"] or 0)
            if op_k and op_k not in entry["ops"]:
                entry["ops"].append(op_k)
        for r in db.execute(
            "SELECT date, COUNT(*) AS n, "
            "COALESCE(SUM(CASE WHEN action='CANDIDATE' THEN 1 ELSE 0 END), 0) AS candidates, "
            "COALESCE(SUM(CASE WHEN action='WATCH' THEN 1 ELSE 0 END), 0) AS watches "
            "FROM live_ai_judgements WHERE date <> '' AND source='live' GROUP BY date"
        ):
            shadow_map[str(r["date"])] = {
                "n": int(r["n"] or 0),
                "candidates": int(r["candidates"] or 0),
                "watches": int(r["watches"] or 0),
            }
        for r in db.execute("SELECT DISTINCT date FROM auction_points WHERE date <> ''"):
            auc_dates.add(str(r[0]))

    # 补充校准统计（calib.stats.recent）中的历史硬规则触发，使未落 SQLite 的早期交易日也能标出算子
    for p in profiles:
        code = str(p.get("stock_code") or "").strip()
        if not code:
            continue
        c_stats = (p.get("calib") or {}).get("stats") or {}
        for op_name, st_obj in c_stats.items():
            if not isinstance(st_obj, dict):
                continue
            for ev_item in (st_obj.get("recent") or []):
                d_k = str(ev_item.get("date") or "").strip()
                if len(d_k) != 10:
                    continue
                entry = sig_by_code.setdefault(d_k, {}).setdefault(code, {"signals": 0, "ops": []})
                if op_name not in entry["ops"]:
                    entry["ops"].append(op_name)
                entry["signals"] = max(int(entry["signals"]), len(entry["ops"]))

    live_clean = str(live_date or "").strip()
    all_dates = set(minute_counts) | set(sig_map) | set(shadow_map) | auc_dates | set(sig_by_code)
    out: list[dict] = []
    for d in sorted(all_dates, reverse=True):
        if live_clean and d == live_clean:
            continue
        wd = weekday_zh(d)
        if not wd:
            continue
        sig = sig_map.get(d, {})
        sh = shadow_map.get(d, {})
        m_cnt = minute_counts.get(d, 0)
        by_code = sig_by_code.get(d, {})
        total_sig_or_rule = max(int(sig.get("n", 0)), sum(int(v.get("signals", 0)) for v in by_code.values()))
        out.append({
            "date": d,
            "weekday": wd,
            "has_minutes": m_cnt > 0,
            "stocks_with_minutes": m_cnt,
            "total_stocks": len(profiles),
            "signals": total_sig_or_rule,
            "formal_signals": int(sig.get("n", 0)),
            "approved_signals": sig.get("approved", 0),
            "filled_signals": sig.get("filled", 0),
            "by_code": by_code,
            "shadow_total": sh.get("n", 0),
            "shadow_candidates": sh.get("candidates", 0),
            "shadow_watches": sh.get("watches", 0),
            "has_auction": d in auc_dates,
        })
    return out


def _day_indicator_frame(symbol: str, date_str: str, is_idx: bool) -> tuple[pd.DataFrame | None, float | None]:
    df = _load_store_cached(symbol)
    if df is None or df.empty or "datetime" not in df:
        return None, None
    days = pd.to_datetime(df["datetime"]).dt.strftime("%Y-%m-%d")
    day_raw = df[days == date_str]
    if day_raw.empty:
        return None, None
    prior = df[days < date_str]
    prev_close = _num(prior["close"].iloc[-1], 6) if len(prior) else None
    slice_df = (
        pd.concat([prior.iloc[-1:].copy(), day_raw.copy()], ignore_index=True)
        if len(prior)
        else day_raw.copy()
    )
    fallback_prev = _num(day_raw["close"].iloc[0], 6) if prev_close is None else None
    ind = indicators.add(slice_df, is_index=is_idx, prev_close_today=fallback_prev)
    day_ind = ind[pd.to_datetime(ind["datetime"]).dt.strftime("%Y-%m-%d") == date_str].reset_index(drop=True)
    if day_ind.empty:
        return None, prev_close
    return day_ind, (prev_close if prev_close is not None else fallback_prev)


def _historical_quote(name: str, day_df: pd.DataFrame, prev_close: float | None) -> dict:
    last_px = _num(day_df["close"].iloc[-1], 4)
    open_col = "open" if "open" in day_df else "close"
    first_open = _num(day_df[open_col].iloc[0], 4) or _num(day_df["close"].iloc[0], 4)
    hi = _num(day_df["high"].max(), 4) if "high" in day_df else _num(day_df["close"].max(), 4)
    lo = _num(day_df["low"].min(), 4) if "low" in day_df else _num(day_df["close"].min(), 4)
    ref_prev = _num(prev_close, 4)
    chg_amt = round(last_px - ref_prev, 4) if (last_px and ref_prev) else None
    chg_pct = round((last_px / ref_prev - 1.0) * 100.0, 2) if (last_px and ref_prev) else None
    amp_pct = round(((hi - lo) / ref_prev) * 100.0, 2) if (hi is not None and lo is not None and ref_prev) else None
    amt_sum = float(pd.to_numeric(day_df["amount"], errors="coerce").fillna(0.0).sum()) if "amount" in day_df else 0.0
    if amt_sum <= 0 and "volume" in day_df:
        amt_sum = float(
            (pd.to_numeric(day_df["close"], errors="coerce").fillna(0.0)
             * pd.to_numeric(day_df["volume"], errors="coerce").fillna(0.0)).sum()
        )
    amt_wan = _num(amt_sum / 10000.0, 2) if amt_sum > 0 else None
    last_ts = pd.Timestamp(day_df["datetime"].iloc[-1]).strftime("%Y%m%d%H%M%S")
    return {
        "名称": name,
        "最新价": last_px,
        "昨收": ref_prev,
        "今开": first_open,
        "最高": hi,
        "最低": lo,
        "涨跌额": chg_amt,
        "涨跌幅": chg_pct,
        "振幅": amp_pct,
        "成交额_万": amt_wan,
        "时间": last_ts,
        "五档": {},
    }


def _anchor_row(role: str, label: str, sym: str, name: str,
                rf: pd.DataFrame | None, r_prev: float | None,
                aligned_last: pd.Series | None) -> dict:
    last_r = rf.iloc[-1] if (rf is not None and len(rf)) else None
    r_px = _num(last_r["close"], 4) if last_r is not None else None
    r_chg = None
    if last_r is not None and last_r.get("chg") is not None and not pd.isna(last_r.get("chg")):
        r_chg = _pct(last_r.get("chg"), 2)
    elif r_px and r_prev:
        r_chg = round((r_px / r_prev - 1.0) * 100.0, 2)
    corr_val = None
    if aligned_last is not None:
        if role == "leader":
            corr_val = _num(aligned_last.get("l_corr"), 3)
        elif role == "etf":
            corr_val = _num(aligned_last.get("e_corr"), 3)
    return {
        "key": role,
        "role": label,
        "code": sym,
        "name": name,
        "price": r_px,
        "chg": r_chg,
        "vwap": _num(last_r.get("vwap"), 3) if last_r is not None else None,
        "dev": _num(last_r.get("dev"), 6) if last_r is not None else None,
        "speed3": _num(last_r.get("speed3"), 6) if last_r is not None else None,
        "pullback": _num(last_r.get("pullback"), 6) if last_r is not None else None,
        "vol_ratio3": _num(last_r.get("vol_ratio3"), 2) if last_r is not None else None,
        "corr": corr_val,
    }


def _serialize_signal_readonly(s: dict, cfg: dict, profile: dict) -> dict:
    code = profile["stock_code"]
    s_px = float(s.get("fill_price") or s.get("price") or 0)
    s_sh = s.get("shares") or _default_shares(profile)
    s_cost = (
        float(s["cost_pct"])
        if s.get("cost_pct") is not None
        else (costs.round_trip_pct(cfg, s_px, s_sh, code=code) if s_px > 0 else None)
    )
    s_be = (
        exit_rules.breakeven_price_for(s_px, s.get("side") or "BUY_T", s_cost or 0.0, cfg, code=code)
        if s_px > 0 and s.get("side") in ("BUY_T", "SELL_T")
        else None
    )
    row_out = {
        k: s.get(k)
        for k in (
            "id", "ts", "op", "side", "price", "target", "stop", "ai_score",
            "ai_action", "ai_reason", "approved", "state", "shares",
            "notional", "fill_price", "close_price", "v_result", "v_net",
        )
    }
    row_out["cost_pct"] = s_cost
    row_out["breakeven_price"] = s_be
    row_out["can_follow"] = False
    row_out["can_reopen"] = False
    row_out["can_edit_close"] = False
    row_out["ref_track"] = None
    return row_out


def build_day_payload(cfg: dict, db: sqlite3.Connection, date_str: str) -> dict:
    """按 Engine.payload() 的契约只读重建指定历史交易日全量工作台数据。"""
    day = _validate_date(date_str)
    wd = weekday_zh(day)
    profiles = list(cfg.get("profiles") or [])
    frame_cache: dict[tuple[str, bool], tuple[pd.DataFrame | None, float | None]] = {}

    def _get_role_frame(sym: str, is_idx: bool) -> tuple[pd.DataFrame | None, float | None]:
        key = (sym, is_idx)
        if key not in frame_cache:
            frame_cache[key] = _day_indicator_frame(sym, day, is_idx)
        return frame_cache[key]

    stocks: list[dict] = []
    total_signals = 0
    latest_shadow_model = ""

    for p in profiles:
        code = p["stock_code"]
        name = p.get("stock_name") or code
        syms = symbols_of(p)
        th = p.get("historical_thresholds") or dict(settings.DEFAULT_THRESHOLDS)
        anchors_cfg = p.get("anchors") or {}
        fallback_names = {
            "stock": name,
            "leader": anchors_cfg.get("leader_name", syms["leader"]),
            "etf": anchors_cfg.get("sector_etf_name", syms["etf"]),
            "index": anchors_cfg.get("market_index_name", syms["index"]),
        }

        role_data = {
            role: _get_role_frame(syms[role], history.is_index(syms[role]))
            for role in ("stock", "leader", "etf", "index")
        }
        stock_df, prev_close = role_data["stock"]

        quote: dict = {}
        row_out: dict = {}
        checks_out: dict = {}
        chart_pts: list[dict] = []
        aligned_last: pd.Series | None = None
        ev_df: pd.DataFrame | None = None

        if stock_df is not None and not stock_df.empty:
            frames = [stock_df]
            for role in ("leader", "etf", "index"):
                rf, _ = role_data[role]
                frames.append(rf if (rf is not None and not rf.empty) else stock_df.iloc[0:0].copy())
            try:
                aligned = rules.align(*frames)
                ev = rules.evaluate(aligned, th, cfg, bid_support=None, require_bid=False)
                if not ev.empty:
                    ev_df = ev.reset_index(drop=True)
                    aligned_last = ev.iloc[-1]
                    row_out = {
                        k: (None if pd.isna(v) else (float(v) if isinstance(v, (int, float)) else v))
                        for k, v in aligned_last.items()
                        if k not in ("datetime", "day")
                    }
                    checks_out = rules.checks(aligned_last, th, cfg, None)
                    base_px = _num(prev_close, 6) or _num(stock_df["close"].iloc[0], 6) or 0.0
                    chart_pts = _chart_points(ev, base_px)
            except Exception as exc:
                logger.debug("历史回看图表构建跳过 %s (%s): %s", code, day, exc)
            quote = _historical_quote(name, stock_df, prev_close)

        auc_rows = journal.auction_on(db, day, code)
        if auc_rows:
            chart_pts = _merge_replay_auction_points(chart_pts, auc_rows, day)

        anchors = [
            _anchor_row(
                role, label, syms[role], fallback_names[role],
                role_data[role][0], role_data[role][1], aligned_last,
            )
            for role, label in (("stock", "★ 底仓"), ("leader", "⚓ 龙头"), ("etf", "📦 行业ETF"), ("index", "🧭 大盘"))
        ]

        sigs = journal.signals_on(db, day, code)
        sig_rows = [_serialize_signal_readonly(s, cfg, p) for s in sigs]
        seen_ops = {s.get("op") for s in sigs if s.get("op")}
        if ev_df is not None and not ev_df.empty:
            tp_r = float(th.get("target_profit_rate", 0.011))
            sl_r = float(th.get("hard_stop_loss", 0.015))
            force_hm_val = settings.hm(str(cfg.get("force_close_at") or "14:52"))
            def_sh = _default_shares(p)
            for op_name, side in rules.OPS.items():
                if op_name in seen_ops or f"op_{op_name}" not in ev_df:
                    continue
                hit_idx = ev_df.index[ev_df[f"op_{op_name}"]]
                if len(hit_idx) == 0:
                    continue
                i = int(hit_idx[0])
                entry_px = _num(ev_df["close"].iloc[i], 4) or 0.0
                if entry_px <= 0:
                    continue
                c_pct = costs.round_trip_pct(cfg, entry_px, def_sh, code=code)
                out_res = history.outcome(ev_df, i, side, tp_r, sl_r, force_hm_val, c_pct, entry=entry_px)
                buy = side == "BUY_T"
                t_px = costs.round_price(entry_px * (1.0 + tp_r if buy else 1.0 - tp_r), code)
                s_px = costs.round_price(entry_px * (1.0 - sl_r if buy else 1.0 + sl_r), code)
                be_px = exit_rules.breakeven_price_for(entry_px, side, c_pct, cfg, code=code)
                bar_ts = pd.Timestamp(ev_df["datetime"].iloc[i]).strftime("%Y-%m-%d %H:%M:%S")
                sig_rows.append({
                    "id": -(i + 1),
                    "ts": bar_ts,
                    "op": op_name,
                    "side": side,
                    "price": entry_px,
                    "target": t_px,
                    "stop": s_px,
                    "ai_score": None,
                    "ai_action": "RULE_HIT",
                    "ai_reason": "历史分时硬规则触发（回放复盘）",
                    "approved": 1,
                    "state": "规则回放",
                    "shares": def_sh,
                    "notional": costs.notional(cfg, entry_px, def_sh),
                    "fill_price": None,
                    "close_price": None,
                    "v_result": out_res.get("result"),
                    "v_net": _num(out_res.get("net"), 6),
                    "cost_pct": c_pct,
                    "breakeven_price": be_px,
                    "can_follow": False,
                    "can_reopen": False,
                    "can_edit_close": False,
                    "ref_track": None,
                    "rule_only": True,
                })
        sig_rows.sort(key=lambda r: str(r.get("ts") or ""))
        total_signals += len(sig_rows)
        approved_n = sum(1 for s in sig_rows if s.get("approved"))
        t_count = sum(1 for s in sig_rows if s.get("fill_price") is not None)

        timeline: list[str] = []
        for s in reversed(sig_rows):
            hhmmss = str(s.get("ts") or "")[11:19] or "--:--:--"
            op = s.get("op") or "信号"
            px = s.get("price")
            px_txt = f"¥{px:.2f}" if isinstance(px, (int, float)) else "--"
            if s.get("rule_only") or s.get("ai_action") == "RULE_HIT":
                score_txt = "硬规则回放"
                verdict_txt = ""
            else:
                score_txt = f"{s['ai_score']}分" if s.get("ai_score") is not None else ""
                verdict_txt = "放行" if s.get("approved") else "未放行"
            res_txt = ""
            if s.get("fill_price") is not None:
                res_txt = f" · 实盘成交 ¥{float(s['fill_price']):.2f}"
                if s.get("close_price") is not None:
                    res_txt += f"→¥{float(s['close_price']):.2f}"
            elif s.get("v_result"):
                v_net = s.get("v_net")
                net_txt = f" ({v_net * 100:+.2f}%)" if isinstance(v_net, (int, float)) else ""
                res_txt = f" · 虚拟{s['v_result']}{net_txt}"
            head_txt = " ".join(x for x in (score_txt, verdict_txt) if x)
            timeline.append(f"{hhmmss} {op} @ {px_txt} · {head_txt}{res_txt}".strip())

        shadow_rows = live_journal.judgements_on(db, day, code, limit=6, source="live")
        shadow_counts = live_journal.daily_counts(db, day, code)
        if not latest_shadow_model and shadow_rows:
            latest_shadow_model = str(shadow_rows[0].get("model") or "")

        stocks.append({
            "code": code,
            "name": name,
            "state": "DONE_TODAY" if t_count > 0 else "IDLE",
            "quote": quote,
            "base_volume": int(p.get("base_volume") or 0),
            "t_volume_limit": int(p.get("t_volume_limit") or 0),
            "default_shares": _default_shares(p),
            "chart": chart_pts,
            "chart_preview": False,
            "preview_date": None,
            "row": row_out,
            "checks": checks_out,
            "fired": [],
            "thresholds": th,
            "calib": p.get("calib", {}),
            "bid_support": None,
            "verdict": None,
            "pending": None,
            "position": None,
            "stale": False,
            "ai_busy": False,
            "calibrating": False,
            "overnight_positions": [],
            "t_count": t_count,
            "signal_count": approved_n,
            "anchors": anchors,
            "timeline": timeline,
            "live_ai": {
                "latest": shadow_rows[0] if shadow_rows else None,
                "recent": shadow_rows[:5],
                "counts": shadow_counts,
                "memory": {},
            },
            "signals": sig_rows,
        })

    secret_push_keys = (
        "email_auth_code", "serverchan_key", "feishu_webhook",
        "wecom_webhook", "email_user", "email_to",
    )
    return {
        "replay_mode": True,
        "replay_date": day,
        "replay_weekday": wd,
        "phase": "历史回看",
        "date": day,
        "updated": "收盘回看",
        "trading_day": True,
        "minute_health": {},
        "costs": {
            "notional": costs.notional(cfg),
            "limit_pct": costs.round_trip_pct(cfg, slippage=0.0),
            "slippage_pct": costs.stress_round_trip_pct(cfg),
            "etf_limit_pct": costs.round_trip_pct(cfg, slippage=0.0, code="513310"),
            "commission_rate": float(cfg.get("fee_commission_rate", costs.DEFAULT_COMMISSION_RATE)),
            "min_commission": float(cfg.get("fee_min_commission", costs.DEFAULT_MIN_COMMISSION)),
            "stamp_duty": float(cfg.get("fee_stamp_duty", costs.DEFAULT_STAMP_DUTY)),
            "transfer_rate": float(cfg.get("fee_transfer_rate", costs.DEFAULT_TRANSFER_RATE)),
        },
        "ai_schedule": {"active": False, "reason": f"历史回看 · {day} ({wd})"},
        "ai_health": {
            "available": True,
            "last_error": "",
            "last_ms": None,
            "calls": total_signals,
            "max_calls": int(cfg.get("max_ai_calls_per_day", 20)),
        },
        "channels": [notify.NAMES[k] for k in notify.targets(cfg)],
        "live_ai": {
            "enabled": bool(cfg.get("live_shadow_enabled", True)),
            "model": latest_shadow_model or str(cfg.get("live_ai_model") or cfg.get("model") or ""),
            "queue_depth": 0,
            "waiting_depth": 0,
            "workers": 0,
            "breaker": {"tripped": False},
            "today": live_journal.summary(db, day),
        },
        "ai_cfg": llm.public_ai_state(cfg),
        "push_cfg": {
            k: (v if (not isinstance(v, str) or k not in secret_push_keys) else ("已配置" if v else ""))
            for k, v in (cfg.get("push") or {}).items()
        },
        "push_log": [],
        "rules": {
            "windows": cfg.get("windows") or [],
            "force_close_at": cfg.get("force_close_at") or "14:52",
            "ai_min_score": cfg.get("ai_min_score", 60),
            "notify_on_rule_pass": bool(cfg.get("notify_on_rule_pass", True)),
            "dynamic_exit_enabled": bool(cfg.get("dynamic_exit_enabled", True)),
            "ref_track_enabled": bool(cfg.get("ref_track_enabled", True)),
            "exit_confirm_manual_close": bool(cfg.get("exit_confirm_manual_close", True)),
            "exit_arm_tp_ratio": float(cfg.get("exit_arm_tp_ratio", 0.65)),
            "exit_arm_min_pct": float(cfg.get("exit_arm_min_pct", 0.0045)),
            "exit_breakeven_buffer": float(cfg.get("exit_breakeven_buffer", 0.0010)),
            "overnight_hold_enabled": bool(cfg.get("overnight_hold_enabled", True)),
            "overnight_stop_loss": float(cfg.get("overnight_stop_loss", 0.020)),
            "overnight_sl_start_at": str(cfg.get("overnight_sl_start_at") or "09:40"),
            "overnight_max_days": int(cfg.get("overnight_max_days", 2)),
        },
        "stocks": stocks,
    }
