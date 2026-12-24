"""量化硬规则过滤层：三个算子（按 PDF 设计）。三个条件同时满足才唤醒 AI。

算子一【急跌错杀型】正T（先买后卖）
    1. 底仓股急跌：偏离分时均线 <= vwap_bias_buy，且 1 分钟 RSI < rsi_oversold
    2. 外部环境安全：行业 ETF 在其分时均线上方，对标龙头近 5 分钟没跳水（涨速 >= 0），大盘 5 分钟涨速 >= -0.3%
    3. 企稳确认：本分钟不再创新低（实盘另加：买一~三挂单量 >= 卖一~三）
算子二【龙头带动型】正T（先买后卖）
    1. 龙头异动：近 3 分钟量 >= 均量 leader_vol_ratio 倍，且 3 分钟急拉 >= leader_burst_speed（或涨幅已 >= leader_burst_chg）
    2. 板块共振：行业 ETF 5 分钟涨速 > 0 且在分时均线上方
    3. 底仓滞涨转强：落后龙头 >= leader_spread_trigger，且刚向上突破分时均线或 5 分钟 MA20
算子三【脉冲衰竭型】倒T（先卖后买）
    1. 底仓股翻红冲高：当日涨幅 >= 0（禁深水反抽误判）且偏离分时均线 >= vwap_bias_sell
    2. 龙头冲高回落（距日内高点回落 >= leader_pullback）或行业 ETF 拐头向下（5 分钟涨速 < 0）
    3. 底仓股仍在高位（距日内高点不超过 0.5%，且已从最高点开始回落 >= 0.1%）
时间窗口：只在 windows 内开新信号；no_buy_after 之后不开正T。
"""
from __future__ import annotations

import pandas as pd

from .settings import hm, in_windows

OPS = {
    "急跌错杀": "BUY_T",
    "龙头补涨": "BUY_T",
    "脉冲衰竭": "SELL_T",
}


def _rolling_corr(s1: pd.Series, s2: pd.Series, window: int = 60, min_periods: int = 12) -> pd.Series:
    a1 = pd.to_numeric(s1, errors="coerce")
    a2 = pd.to_numeric(s2, errors="coerce")
    return a1.rolling(window, min_periods=min_periods).corr(a2)


def _pair_corr_slice(sub: pd.DataFrame, prefix: str) -> pd.Series:
    cs = _rolling_corr(sub["speed3"], sub[f"{prefix}_speed3"]) if f"{prefix}_speed3" in sub else pd.Series(float("nan"), index=sub.index)
    cc = _rolling_corr(sub["chg"], sub[f"{prefix}_chg"]) if f"{prefix}_chg" in sub else pd.Series(float("nan"), index=sub.index)
    both = cs.notna() & cc.notna()
    combined = cs.combine_first(cc)
    combined = combined.where(~both, 0.6 * cs + 0.4 * cc)
    return combined.clip(-1.0, 1.0).fillna(0.5)


def _pair_corr(out: pd.DataFrame, prefix: str) -> pd.Series:
    """结合3分钟涨速与日内涨跌幅的近60分钟日内滚动相关系数；按交易日重置避免跨夜跳空污染早盘联动度，样本不足或常量序列回退中性 0.5。"""
    if out.empty:
        return pd.Series(dtype=float, index=out.index)
    if "day" not in out.columns or out["day"].nunique(dropna=False) <= 1:
        return _pair_corr_slice(out, prefix)
    parts = [_pair_corr_slice(grp, prefix) for _, grp in out.groupby("day", sort=False)]
    return pd.concat(parts).reindex(out.index).fillna(0.5)


def align(stock: pd.DataFrame, leader: pd.DataFrame, etf: pd.DataFrame, index: pd.DataFrame) -> pd.DataFrame:
    """按分钟对齐四个标的（指标已由 indicators.add 算好）。

    锚定标的偶尔缺失个别零成交分钟时，仅对同日已出现的连续指标前向填充，
    避免注入未来信息，也防止左连接产生 NaN 导致整行规则与看板静默失效。
    """
    keep = ["datetime", "close", "vwap", "dev", "chg", "rsi", "speed3", "speed5", "vol_ratio3",
            "pullback", "day_high", "ma20_5m", "cross_up_vwap", "cross_up_ma", "stabilized"]
    extra_stock = [c for c in ("open", "day_high_age", "wave_high", "wave_pullback") if c in stock.columns]
    out = stock[keep + extra_stock + ["hm", "day", "high", "low", "volume"]].copy()
    for name, d in (("l", leader), ("e", etf), ("i", index)):
        out = out.merge(d[keep].add_prefix(f"{name}_").rename(columns={f"{name}_datetime": "datetime"}),
                        on="datetime", how="left")
    anchor_cols = [c for c in out.columns if c.startswith(("l_", "e_", "i_"))]
    bool_cols = [c for c in anchor_cols if c.endswith(("cross_up_vwap", "cross_up_ma", "stabilized"))]
    num_cols = [c for c in anchor_cols if c not in bool_cols]
    if num_cols:
        out[num_cols] = out.groupby("day", sort=False)[num_cols].ffill()
    for c in bool_cols:
        out[c] = out[c].astype("boolean").fillna(False).astype(bool)
    out["l_corr"] = _pair_corr(out, "l")
    out["e_corr"] = _pair_corr(out, "e")
    return out


def _op3_wave_fallback_mask(age, chg, dev, pullback, wave_pb):
    """当日高点已出现在 >=15 分钟前且二次强冲（涨幅>=3% 且偏离>=1.2%）时，改用高点后近30分钟波段高点。"""
    return (
        (age >= 15)
        & pd.notna(chg) & (chg >= 0.03)
        & pd.notna(dev) & (dev >= 0.012)
        & pd.notna(pullback) & (pullback < -0.005)
        & pd.notna(wave_pb)
    )


def evaluate(a: pd.DataFrame, th: dict, cfg: dict, bid_support: bool | None = None,
             require_bid: bool = False) -> pd.DataFrame:
    """逐分钟算三个算子是否触发（布尔列 op_急跌错杀 等）。a = align() 的结果。

    实盘 `require_bid=True` 时，算子一必须额外满足五档买盘托单；缺失五档按不满足处理。
    历史回放没有五档数据，默认 `require_bid=False`，避免把整个算子一从回放里抹掉。
    """
    win = a["hm"].apply(lambda t: in_windows(int(t), cfg["windows"]))
    buy_ok = win & (a["hm"] < hm(cfg["no_buy_after"]))
    bid_ok = bool(bid_support is True) if require_bid else True

    e_speed3 = a["e_speed3"] if "e_speed3" in a else pd.Series(float("nan"), index=a.index)
    l_speed3 = a["l_speed3"] if "l_speed3" in a else pd.Series(float("nan"), index=a.index)
    l_corr = a["l_corr"] if "l_corr" in a else pd.Series(0.5, index=a.index)
    e_corr = a["e_corr"] if "e_corr" in a else pd.Series(0.5, index=a.index)
    i_chg = a["i_chg"] if "i_chg" in a else pd.Series(float("nan"), index=a.index)
    e_chg = a["e_chg"] if "e_chg" in a else pd.Series(float("nan"), index=a.index)
    e_dev = (
        a["e_dev"] if "e_dev" in a
        else (a["e_close"] / a["e_vwap"].where(a["e_vwap"] > 0) - 1.0)
    )
    idx_drop_block = float(cfg.get("op1_index_drop_block", -0.020))
    pm_etf_drop_block = float(cfg.get("op1_pm_etf_drop_block", -0.025))
    op1_etf_min_dev = cfg.get("op1_etf_speed3_min_dev", -0.004)
    op1_max_chg = cfg.get("op1_max_chg", 0.0)
    op2_min_l_corr = cfg.get("op2_min_l_corr", 0.25)
    op2_min_e_corr = cfg.get("op2_min_e_corr", 0.25)
    op3_lpb_max_es5 = cfg.get("op3_leader_pb_max_e_speed5", 0.002)
    op3_surge_etf = cfg.get("op3_sector_surge_etf_chg", 0.020)
    op3_surge_lag = cfg.get("op3_sector_surge_lag", 0.015)

    etf_decoupled = (e_corr < 0.20) & (a["i_speed5"] >= -0.002)
    leader_decoupled = (l_corr < 0.25) & (a["i_speed5"] >= -0.003)
    # D-036：OP3 脱钩时屏蔽无关龙头/ETF条件（防 OR 穿透），双锚点脱钩改用自身显著高偏离 >= +2.0%
    l_linked = l_corr >= 0.25
    e_linked = e_corr >= 0.25
    indep_exhaust = (~l_linked) & (~e_linked) & (a["dev"] >= 0.020)
    # D-038：OP3 仅凭龙头距日高回落触发时，若关联行业ETF 5分钟仍在强拉（> +0.20%）视为早盘旧高/深V反攻陷阱
    l_pb_not_surging = (
        True if op3_lpb_max_es5 is None
        else ((~e_linked) | a["e_speed5"].isna() | (a["e_speed5"] <= float(op3_lpb_max_es5)))
    )
    l_pb_ok = l_linked & (a["l_pullback"] <= -th["leader_pullback"]) & l_pb_not_surging
    # D-038：强联动板块大涨（ETF日涨 >= +2.0%）且底仓明显落后龙头（>= +1.5%）时，禁在主升补涨浪逆势倒T
    sector_surge_block = (
        e_linked
        & pd.notna(e_chg) & (e_chg >= float(op3_surge_etf))
        & pd.notna(a["l_chg"]) & pd.notna(a["chg"])
        & ((a["l_chg"] - a["chg"]) >= float(op3_surge_lag))
    ) if (op3_surge_etf is not None and op3_surge_lag is not None) else False

    etf_in_vwap = a["e_close"] >= a["e_vwap"]
    pm_etf_weak = (a["hm"] >= 1300) & (~etf_decoupled) & pd.notna(e_chg) & (e_chg <= pm_etf_drop_block) & (~etf_in_vwap)
    # D-039：ETF 3分微弹旁路仅在均线下方浅破（e_dev >= -0.40%）时生效，深破均线视为板块共振砸盘严禁接飞刀
    etf_speed3_ok = (e_speed3 >= 0.0005) & (
        True if op1_etf_min_dev is None else (e_dev.notna() & (e_dev >= float(op1_etf_min_dev)))
    )
    etf_ok = (etf_in_vwap | etf_speed3_ok | etf_decoupled) & (~pm_etf_weak)
    op1_chg_ok = True if op1_max_chg is None else (a["chg"].isna() | (a["chg"] <= float(op1_max_chg)))
    i_chg_ok = i_chg.isna() | (i_chg > idx_drop_block)
    leader_ok = (((l_speed3.fillna(a["l_speed5"]) >= 0) | (a["l_speed5"] >= 0)) & (a["l_speed5"] >= -0.002)) | leader_decoupled
    op1 = (buy_ok
           & op1_chg_ok
           & (a["dev"] <= th["vwap_bias_buy"]) & (a["rsi"] < th["rsi_oversold"])
           & etf_ok & leader_ok
           & (a["i_speed5"] >= -0.003) & i_chg_ok & a["stabilized"] & bid_ok)
    burst = (a["l_speed3"] >= th["leader_burst_speed"]) | (a["l_chg"] >= th["leader_burst_chg"])
    op2_l_linked = True if op2_min_l_corr is None else (l_corr >= float(op2_min_l_corr))
    op2_e_linked = True if op2_min_e_corr is None else (e_corr >= float(op2_min_e_corr))
    op2 = (buy_ok
           & op2_l_linked & op2_e_linked
           & (a["l_vol_ratio3"] >= th["leader_vol_ratio"]) & burst
           & (e_speed3.fillna(a["e_speed5"]) > 0) & (a["e_close"] >= a["e_vwap"])
           & ((a["l_chg"] - a["chg"]) >= th["leader_spread_trigger"])
           & (a["cross_up_vwap"] | a["cross_up_ma"] | ((a["speed3"] >= 0.002) & (a["dev"] <= 0.004))))
    day_high_age = pd.to_numeric(a["day_high_age"], errors="coerce").fillna(0) if "day_high_age" in a else pd.Series(0, index=a.index)
    wave_pb = pd.to_numeric(a["wave_pullback"], errors="coerce") if "wave_pullback" in a else pd.Series(float("nan"), index=a.index)
    wave_fallback = _op3_wave_fallback_mask(day_high_age, a["chg"], a["dev"], a["pullback"], wave_pb)
    eff_pb = a["pullback"].where(~wave_fallback, wave_pb)
    op3 = (win
           & pd.notna(a["chg"]) & (a["chg"] >= 0)
           & (a["dev"] >= th["vwap_bias_sell"])
           & (l_pb_ok | (e_linked & (a["e_speed5"] < 0)) | indep_exhaust)
           & (~sector_surge_block)
           & (eff_pb <= -0.001) & (eff_pb >= -0.005))
    a = a.copy()
    a["op_急跌错杀"], a["op_龙头补涨"], a["op_脉冲衰竭"] = op1.fillna(False), op2.fillna(False), op3.fillna(False)
    return a


def checks(row: pd.Series, th: dict, cfg: dict, bid_support: bool | None = None) -> dict[str, list[dict]]:
    """最新一分钟每个算子每个条件的满足情况 —— 给网页的进度条和 AI 的上下文用。"""
    t = int(row["hm"])
    win = in_windows(t, cfg["windows"])
    buy_win = win and t < hm(cfg["no_buy_after"])

    def c(label, value, need, ok):
        v = None if value is None or pd.isna(value) else float(value)
        if v is None:
            shown = ""
        elif "RSI" in label:
            shown = f"{v:.0f}"
        elif "量比" in label:
            shown = f"{v:.1f}倍"
        elif label == "时间窗口":
            shown = f"{int(v) // 100:02d}:{int(v) % 100:02d}"
        else:
            shown = f"{v:+.2%}"
        return {"label": label, "value": v, "shown": shown, "need": need, "ok": bool(ok)}

    spread = row["l_chg"] - row["chg"]
    es3 = row["e_speed3"] if "e_speed3" in row.index else float("nan")
    ls3 = row["l_speed3"] if "l_speed3" in row.index else row["l_speed5"]
    l_corr = float(row["l_corr"]) if "l_corr" in row.index and pd.notna(row["l_corr"]) else 0.5
    e_corr = float(row["e_corr"]) if "e_corr" in row.index and pd.notna(row["e_corr"]) else 0.5
    i_chg_val = row["i_chg"] if "i_chg" in row.index else float("nan")
    e_chg_val = row["e_chg"] if "e_chg" in row.index else float("nan")
    e_dev_val = (
        row["e_dev"] if ("e_dev" in row.index and pd.notna(row["e_dev"]))
        else ((row["e_close"] / row["e_vwap"] - 1.0) if (pd.notna(row["e_close"]) and pd.notna(row["e_vwap"]) and row["e_vwap"] > 0) else float("nan"))
    )
    idx_drop_block = float(cfg.get("op1_index_drop_block", -0.020))
    pm_etf_drop_block = float(cfg.get("op1_pm_etf_drop_block", -0.025))
    op1_etf_min_dev = cfg.get("op1_etf_speed3_min_dev", -0.004)
    op1_max_chg = cfg.get("op1_max_chg", 0.0)
    op2_min_l_corr = cfg.get("op2_min_l_corr", 0.25)
    op2_min_e_corr = cfg.get("op2_min_e_corr", 0.25)
    op3_lpb_max_es5 = cfg.get("op3_leader_pb_max_e_speed5", 0.002)
    op3_surge_etf = cfg.get("op3_sector_surge_etf_chg", 0.020)
    op3_surge_lag = cfg.get("op3_sector_surge_lag", 0.015)
    etf_decoupled = (e_corr < 0.20) and pd.notna(row["i_speed5"]) and (row["i_speed5"] >= -0.002)
    leader_decoupled = (l_corr < 0.25) and pd.notna(row["i_speed5"]) and (row["i_speed5"] >= -0.003)
    l_linked = l_corr >= 0.25
    e_linked = e_corr >= 0.25
    indep_exhaust = (not l_linked) and (not e_linked) and pd.notna(row["dev"]) and (row["dev"] >= 0.020)

    etf_in_vwap = pd.notna(row["e_close"]) and pd.notna(row["e_vwap"]) and (row["e_close"] >= row["e_vwap"])
    pm_etf_weak = (
        (t >= 1300) and (not etf_decoupled)
        and pd.notna(e_chg_val) and (float(e_chg_val) <= pm_etf_drop_block)
        and (not etf_in_vwap)
    )
    etf_s3_raw = pd.notna(es3) and (float(es3) >= 0.0005)
    etf_speed3_ok = etf_s3_raw and (
        True if op1_etf_min_dev is None else (pd.notna(e_dev_val) and float(e_dev_val) >= float(op1_etf_min_dev))
    )
    etf_ok = (etf_in_vwap or etf_speed3_ok or etf_decoupled) and (not pm_etf_weak)
    op1_chg_ok = True if op1_max_chg is None else ((not pd.notna(row["chg"])) or (float(row["chg"]) <= float(op1_max_chg)))
    i_chg_ok = (not pd.notna(i_chg_val)) or (float(i_chg_val) > idx_drop_block)
    etf_val = es3 if pd.notna(es3) else e_dev_val
    ls3_val = ls3 if pd.notna(ls3) else row["l_speed5"]
    leader_raw_ok = (
        ((pd.notna(ls3_val) and ls3_val >= 0) or (pd.notna(row["l_speed5"]) and row["l_speed5"] >= 0))
        and pd.notna(row["l_speed5"]) and row["l_speed5"] >= -0.002
    )
    leader_ok = leader_raw_ok or leader_decoupled
    op2_es3 = es3 if pd.notna(es3) else row["e_speed5"]
    op2_l_linked = True if op2_min_l_corr is None else (l_corr >= float(op2_min_l_corr))
    op2_e_linked = True if op2_min_e_corr is None else (e_corr >= float(op2_min_e_corr))
    op2_linked = bool(op2_l_linked and op2_e_linked)
    op2_etf_ok = (
        pd.notna(op2_es3) and op2_es3 > 0 and pd.notna(row["e_close"])
        and pd.notna(row["e_vwap"]) and row["e_close"] >= row["e_vwap"]
    )
    op2_entry_ok = bool(
        (pd.notna(row["cross_up_vwap"]) and row["cross_up_vwap"])
        or (pd.notna(row["cross_up_ma"]) and row["cross_up_ma"])
        or (pd.notna(row["speed3"]) and row["speed3"] >= 0.002 and pd.notna(row["dev"]) and row["dev"] <= 0.004)
    )
    l_pb_raw_ok = l_linked and pd.notna(row["l_pullback"]) and row["l_pullback"] <= -th["leader_pullback"]
    l_pb_not_surging = (
        True if op3_lpb_max_es5 is None
        else ((not e_linked) or (not pd.notna(row["e_speed5"])) or (float(row["e_speed5"]) <= float(op3_lpb_max_es5)))
    )
    l_pb_ok = l_pb_raw_ok and l_pb_not_surging
    e_sp5_ok = e_linked and pd.notna(row["e_speed5"]) and row["e_speed5"] < 0
    sector_surge_block = bool(
        op3_surge_etf is not None and op3_surge_lag is not None
        and e_linked
        and pd.notna(e_chg_val) and float(e_chg_val) >= float(op3_surge_etf)
        and pd.notna(spread) and float(spread) >= float(op3_surge_lag)
    )
    l_pb_txt = f"{row['l_pullback']:+.2%}" if pd.notna(row["l_pullback"]) else "--"
    e_sp5_txt = f"{row['e_speed5']:+.2%}" if pd.notna(row["e_speed5"]) else "--"
    raw_age = row["day_high_age"] if "day_high_age" in row.index else 0
    age_val = int(raw_age) if pd.notna(raw_age) else 0
    raw_wpb = row["wave_pullback"] if "wave_pullback" in row.index else float("nan")
    wave_fallback = bool(_op3_wave_fallback_mask(age_val, row["chg"], row["dev"], row["pullback"], raw_wpb))
    eff_pb = raw_wpb if wave_fallback else row["pullback"]
    pb_chk = c("自身见顶回落", eff_pb, "-0.5% ~ -0.1%",
               bool(pd.notna(eff_pb) and -0.005 <= eff_pb <= -0.001))
    if wave_fallback and pb_chk["shown"]:
        pb_chk["shown"] += " (30分波段高点兜底)"
    etf_dev_hint = f"(且ETF偏离>={float(op1_etf_min_dev):+.1%})" if op1_etf_min_dev is not None else ""
    etf_chk = c("行业ETF在均线上/止跌", etf_val, f">= 均线 或 ETF 3分涨速 >= +0.05%{etf_dev_hint}（午盘跌<={pm_etf_drop_block:.1%}且均线下拦截）", etf_ok)
    if pm_etf_weak:
        etf_chk["shown"] = f"{etf_chk['shown']} (午盘ETF深跌{float(e_chg_val):+.2%}均线下)"
    elif etf_s3_raw and (not etf_in_vwap) and (not etf_speed3_ok) and (not etf_decoupled) and pd.notna(e_dev_val):
        etf_chk["shown"] = f"{etf_chk['shown']} (ETF深破均线{float(e_dev_val):+.2%}禁旁路)"
    elif etf_decoupled and not (etf_in_vwap or etf_speed3_ok):
        etf_chk["shown"] = f"{etf_chk['shown']} (ETF脱钩豁免)" if etf_chk["shown"] else "ETF脱钩豁免"
    leader_chk = c("龙头3/5分钟止跌", ls3_val, "3分/5分任一 >= 0 且5分 >= -0.2%", leader_ok)
    if leader_decoupled and not leader_raw_ok:
        leader_chk["shown"] = f"{leader_chk['shown']} (龙头脱钩豁免)" if leader_chk["shown"] else "龙头脱钩豁免"
    idx_chk = c(
        "大盘5分钟涨速",
        row["i_speed5"],
        f">= -0.30% 且大盘日跌幅 > {idx_drop_block:.1%}",
        pd.notna(row["i_speed5"]) and row["i_speed5"] >= -0.003 and i_chg_ok,
    )
    if not i_chg_ok and pd.notna(i_chg_val):
        idx_chk["shown"] = f"{idx_chk['shown']} (大盘日跌{float(i_chg_val):+.2%}禁接飞刀)"
    ext_shown = f"龙头 {l_pb_txt}{'(脱钩忽略)' if not l_linked else ''} / ETF5分 {e_sp5_txt}{'(脱钩忽略)' if not e_linked else ''}"
    if l_pb_raw_ok and not l_pb_not_surging:
        ext_shown += " (ETF急拉忽略旧高回落)"
    if indep_exhaust and not (l_pb_ok or e_sp5_ok):
        ext_shown += " (独立行情高偏离>=+2.0%)"
    if sector_surge_block:
        ext_shown += f" (板块强涨{float(e_chg_val):+.2%}+落后龙头{float(spread):+.2%}禁逆势倒T)"
    lpb_need_tail = f"(且ETF5分<=+{float(op3_lpb_max_es5):.1%})" if op3_lpb_max_es5 is not None else ""
    op1_chks = [
        c("时间窗口", t, " / ".join(cfg["windows"]), buy_win),
    ]
    if op1_max_chg is not None:
        op1_chks.append(c("当日涨幅", row["chg"], f"<= {float(op1_max_chg):+.2%}（禁红盘高台跳水）", op1_chg_ok))
    op1_chks.extend([
        c("偏离分时均线", row["dev"], f"<= {th['vwap_bias_buy']:+.2%}", pd.notna(row["dev"]) and row["dev"] <= th["vwap_bias_buy"]),
        c("1分钟RSI", row["rsi"], f"< {th['rsi_oversold']}", pd.notna(row["rsi"]) and row["rsi"] < th["rsi_oversold"]),
        etf_chk,
        leader_chk,
        idx_chk,
        c("企稳（不再创新低）", None, "是", bool(pd.notna(row["stabilized"]) and row["stabilized"])),
    ])
    op2_chks = [
        c("时间窗口", t, " / ".join(cfg["windows"]), buy_win),
    ]
    if op2_min_l_corr is not None or op2_min_e_corr is not None:
        need_parts = []
        if op2_min_l_corr is not None:
            need_parts.append(f"龙头 >= {float(op2_min_l_corr):.2f}")
        if op2_min_e_corr is not None:
            need_parts.append(f"ETF >= {float(op2_min_e_corr):.2f}")
        op2_chks.append({
            "label": "龙头/ETF联动度",
            "value": min(l_corr, e_corr),
            "shown": f"龙头 {l_corr:+.2f} / ETF {e_corr:+.2f}" + ("" if op2_linked else " (脱钩禁补涨)"),
            "need": " 且 ".join(need_parts),
            "ok": op2_linked,
        })
    op2_chks.extend([
        c("龙头3分钟量比", row["l_vol_ratio3"], f">= {th['leader_vol_ratio']}",
          pd.notna(row["l_vol_ratio3"]) and row["l_vol_ratio3"] >= th["leader_vol_ratio"]),
        c("龙头3分钟急拉/涨幅", row["l_speed3"], f">= {th['leader_burst_speed']:+.1%} 或涨幅 >= {th['leader_burst_chg']:.0%}",
          (pd.notna(row["l_speed3"]) and row["l_speed3"] >= th["leader_burst_speed"])
          or (pd.notna(row["l_chg"]) and row["l_chg"] >= th["leader_burst_chg"])),
        c("ETF3分转升且在均线上", es3, "> 0 且在均线上", op2_etf_ok),
        c("落后龙头", spread, f">= {th['leader_spread_trigger']:.1%}", pd.notna(spread) and spread >= th["leader_spread_trigger"]),
        c("刚站上均线/温和启动", None, "站上均线/MA20 或 3分>=+0.2%", op2_entry_ok),
    ])
    out = {
        "急跌错杀": op1_chks,
        "龙头补涨": op2_chks,
        "脉冲衰竭": [
            c("时间窗口", t, " / ".join(cfg["windows"]), win),
            c("当日涨幅", row["chg"], ">= +0.00%", pd.notna(row["chg"]) and row["chg"] >= 0),
            c("偏离分时均线", row["dev"], f">= {th['vwap_bias_sell']:+.2%}", pd.notna(row["dev"]) and row["dev"] >= th["vwap_bias_sell"]),
            {
                "label": "龙头回落或ETF转负",
                "value": None if pd.isna(row["l_pullback"]) else float(row["l_pullback"]),
                "shown": ext_shown,
                "need": f"相关龙头 <= -{th['leader_pullback']:.1%}{lpb_need_tail} 或相关ETF5分 < 0（双脱钩需偏离>=+2.0%，板块强涨滞涨禁倒T）",
                "ok": bool((l_pb_ok or e_sp5_ok or indep_exhaust) and (not sector_surge_block)),
            },
            pb_chk,
        ],
    }
    out["急跌错杀"].append({
        "label": "买盘托单", "value": None,
        "shown": "数据缺失" if bid_support is None else ("达标" if bid_support else "不达标"),
        "need": "买一~三 >= 卖一~三", "ok": bid_support is True,
    })
    return out


def fired(row: pd.Series) -> list[str]:
    return [op for op in OPS if bool(row.get(f"op_{op}", False))]
