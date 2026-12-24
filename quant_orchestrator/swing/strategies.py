"""V2.2 盘前四策略弹性评分引擎（ST正则词边界 + 停牌硬剔除 + 5亿口径统一 + 双分保留）。"""
from __future__ import annotations

import math
import re
from typing import Any

from . import settings

STRATEGY_LABELS = {
    "A_deep_dip": "A·冰点错杀/深水分歧低吸",
    "B_anti_nuke": "B·指数偏离压异动反核",
    "C_ma_swing": "C·多头均线MACD 5日波段",
    "D_cycle_rot": "D·出监管二波/防御跷跷板",
}

# P1：带词边界的 ST 匹配，防止误杀含 TEST / LIST / BEST / POST / FIRST / STEM 的新闻标题
_ST_NEWS_RE = re.compile(r"(?<![A-Za-z])\*?ST(?![A-Za-z])", re.IGNORECASE)


def _safe_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _news_hits_keyword(title: str, kw: str) -> bool:
    if not kw:
        return False
    if kw.upper() == "ST":
        return bool(_ST_NEWS_RE.search(title))
    return kw in title


def check_hard_vetoes(
    feat: dict[str, Any],
    code: str,
    name: str,
    cfg: dict,
    news_titles: list[str] | None = None,
) -> list[str]:
    """V2.2 跨周期通用硬底线（主板非ST/黑名单、非停牌、流动性>=5亿、非一字死封、无硬利空）。"""
    vetoes: list[str] = []
    u = cfg.get("universe") or {}
    c = settings.clean_code(code)

    if u.get("main_board_only", True) and not settings.is_main_board(c):
        vetoes.append("非沪深主板(剔除300/688/北交所)")
    if "ST" in str(name or "").upper() or "退" in str(name or ""):
        vetoes.append("ST/退市风险标的")
    if c in set(settings.clean_code(x) for x in (u.get("blacklist_codes") or [])):
        vetoes.append("个人禁买/黑名单标的")

    px = _safe_float(feat.get("close"))
    if px is None or px < float(u.get("min_price", 3.0)) or px > float(u.get("max_price", 80.0)):
        vetoes.append(f"价格越界({px})")

    # P1：停牌/零成交硬剔除，避免 vol=0 导致 vol_ratio=0.0 在缩量策略反吃加分
    vol = _safe_float(feat.get("volume"))
    if vol is not None and vol <= 0:
        vetoes.append("当日停牌/零成交")

    ma5_amt = _safe_float(feat.get("ma5_amount_yi"))
    min_amt = float(u.get("min_daily_amount_yi", 5.0))
    if ma5_amt is not None and ma5_amt < min_amt:
        vetoes.append(f"流动性不足(5日均额{ma5_amt:.2f}亿<{min_amt}亿)")

    if feat.get("is_one_word_ld"):
        vetoes.append("前日一字死封跌停(流动性枯竭)")

    if news_titles:
        kws = u.get("blacklist_keywords") or []
        for title in news_titles:
            for kw in kws:
                if _news_hits_keyword(str(title), str(kw)):
                    vetoes.append(f"新增硬利空({kw}): {str(title)[:26]}")
                    break
            if any(v.startswith("新增硬利空") for v in vetoes):
                break
    return vetoes


def compute_elastic_adjustments(
    feat: dict[str, Any],
    cfg: dict,
    circ_mv_yi: float | None = None,
) -> tuple[float, float, list[str]]:
    """宽区间弹性加/扣分器，返回 (总调分, 仅市值调分, 明细标签)。"""
    u = cfg.get("universe") or {}
    delta = 0.0
    mv_delta = 0.0
    notes: list[str] = []

    if circ_mv_yi is not None and circ_mv_yi > 0:
        if 60.0 <= circ_mv_yi <= 150.0:
            mv_delta = 8.0
            notes.append(f"黄金中盘({circ_mv_yi:.0f}亿 +8)")
        elif float(u.get("gold_mv_min_yi", 50.0)) <= circ_mv_yi <= float(u.get("gold_mv_max_yi", 200.0)):
            mv_delta = 4.0
            notes.append(f"舒适市值({circ_mv_yi:.0f}亿 +4)")
        elif circ_mv_yi < float(u.get("small_mv_penalty_yi", 45.0)):
            mv_delta = -14.0
            notes.append(f"小盘易核({circ_mv_yi:.0f}亿 -14)")
        elif circ_mv_yi > float(u.get("large_mv_penalty_yi", 350.0)):
            mv_delta = -8.0
            notes.append(f"大盘弹性弱({circ_mv_yi:.0f}亿 -8)")
        delta += mv_delta

    ov = _safe_float(feat.get("overhead_supply_pct"))
    if ov is not None:
        if ov < 0.18:
            delta += 6.0
            notes.append(f"筹码极轻({ov*100:.0f}% +6)")
        elif ov >= 0.45:
            delta -= 20.0
            notes.append(f"重套牢压制({ov*100:.0f}% -20)")
        elif ov >= 0.35:
            delta -= 8.0
            notes.append(f"中度套牢({ov*100:.0f}% -8)")

    chg = _safe_float(feat.get("chg")) or 0.0
    vr = _safe_float(feat.get("vol_ratio"))
    if chg <= -0.080 and vr is not None:
        if vr >= 1.80:
            delta -= 35.0
            notes.append(f"巨量派发跌停(量比{vr:.2f}x -35)")
        elif vr >= 1.40:
            delta -= 16.0
            notes.append(f"放量下杀(量比{vr:.2f}x -16)")

    if feat.get("is_double_top"):
        delta -= 22.0
        notes.append("高位对子顶(-22)")

    amt5 = _safe_float(feat.get("ma5_amount_yi")) or 0.0
    if amt5 >= 8.0:
        delta += 5.0
        notes.append(f"高流动性({amt5:.1f}亿 +5)")
    return delta, mv_delta, notes


def evaluate_premarket_candidate(
    feat: dict[str, Any],
    code: str,
    name: str,
    sector: str,
    cfg: dict,
    circ_mv_yi: float | None = None,
    news_titles: list[str] | None = None,
    regime_state: str = "PASS",
    fading_sectors: set[str] | None = None,
) -> dict[str, Any] | None:
    """评估单只股票在 T-1 收盘后是否入选次日观察池（V2.2 弹性评分口径）。"""
    if not feat or _safe_float(feat.get("close")) is None:
        return None

    vetoes = check_hard_vetoes(feat, code, name, cfg, news_titles=news_titles)
    if vetoes:
        return None

    enabled = cfg.get("strategies") or {}
    p = cfg.get("params") or {}
    u = cfg.get("universe") or {}
    min_score = float(u.get("min_quant_score", 70.0))

    close = float(feat["close"])
    chg = _safe_float(feat.get("chg")) or 0.0
    lu5 = int(feat.get("lu_5d") or 0)
    lu10 = int(feat.get("lu_10d") or 0)
    lu20 = int(feat.get("lu_20d") or 0)
    ld5 = int(feat.get("ld_5d") or 0)
    is_lu = bool(feat.get("is_lu"))
    vr = _safe_float(feat.get("vol_ratio"))
    ret5 = _safe_float(feat.get("ret_5d"))
    dev10 = _safe_float(feat.get("dev_10d"))
    dev10_prev = _safe_float(feat.get("dev_10d_prev"))
    dev30 = _safe_float(feat.get("dev_30d"))
    base_roll_next = _safe_float(feat.get("base_roll_next_10d_chg"))
    ma5 = _safe_float(feat.get("ma5"))
    ma10 = _safe_float(feat.get("ma10"))
    ma20 = _safe_float(feat.get("ma20"))
    ma_bull = bool(feat.get("ma_bull"))
    dist_ma5 = _safe_float(feat.get("dist_ma5"))
    dist_ma10 = _safe_float(feat.get("dist_ma10"))
    dist_ma20 = _safe_float(feat.get("dist_ma20"))
    macd_shrink = bool(feat.get("macd_above_zero_shrinking"))
    high_10d = _safe_float(feat.get("high_10d")) or close
    high_20d = _safe_float(feat.get("high_20d")) or high_10d
    days_since_lu = int(feat.get("days_since_lu") or 999)
    ov = _safe_float(feat.get("overhead_supply_pct")) or 0.0

    in_fading = bool(fading_sectors and sector and sector in fading_sectors)
    defensive_sectors = set(p.get("d_defensive_sectors") or [])
    is_defensive = any(ds in (sector or "") for ds in defensive_sectors)

    elastic_delta, mv_delta, elastic_notes = compute_elastic_adjustments(feat, cfg, circ_mv_yi=circ_mv_yi)
    matches: list[tuple[str, float, dict]] = []

    # 策略 B：基准指数偏离压异动反核（仅 PASS / ICE_PANIC）
    if enabled.get("B_anti_nuke", True) and regime_state in ("PASS", "ICE_PANIC"):
        prev_drop_ok = chg <= float(p.get("b_prev_drop_max", -0.080))
        vol_ok = vr is not None and vr <= float(p.get("b_max_vol_ratio", 1.15))
        near_dev = (
            (dev10_prev is not None and dev10_prev >= float(p.get("b_min_dev10_prev", 0.70)))
            or (dev30 is not None and dev30 >= 1.50)
            or (lu10 >= int(p.get("b_min_lu_10d_alt", 3)) and (dev10_prev or 0.0) >= 0.35)
        )
        ma_ok = dist_ma5 is not None and -0.10 <= dist_ma5 <= 0.08 and (dist_ma10 is None or dist_ma10 >= -0.09)
        if prev_drop_ok and vol_ok and near_dev and ma_ok and ld5 <= 1:
            score = 68.0 + elastic_delta
            if vr <= 0.55:
                score += 14.0
            elif vr <= 0.90:
                score += 7.0
            if dev10_prev is not None and dev10_prev >= 0.85:
                score += 10.0
            if regime_state == "ICE_PANIC":
                score += 8.0
            if base_roll_next is not None and base_roll_next >= 0.05:
                score += 4.0
            plan = {
                "entry_low_pct": -0.100,
                "entry_high_pct": -0.065,
                "target_zone": f"{close * 0.90:.2f} ~ {close * 0.935:.2f}（地板/深水共振撬板）",
                "key_resistance": round(max(high_10d, close * 1.10), 2),
                "t1_key_level": round(close, 2),
                "tp_pct": float(p.get("b_tp_pct", 0.090)),
                "sl_pct": float(p.get("b_sl_pct", -0.065)),
                "max_hold_days": 1,
                "max_pos_pct": min(0.30, float(cfg.get("max_single_pos_pct", 0.35))),
                "rationale": (
                    f"前前日对指数10日偏离{(dev10_prev or 0)*100:+.1f}%→昨日非一字缩量跌停({chg*100:.1f}%, 量比{vr:.2f}x)压至{(dev10 or 0)*100:+.1f}%，"
                    f"次日滑出基数日{(base_roll_next or 0)*100:+.1f}%，待早盘封单真实吃单递减+板块锚点共振撬板"
                ),
            }
            matches.append(("B_anti_nuke", score, plan))

    # 策略 A：主板核心冰点错杀 / 断板深水低吸（仅 PASS / ICE_PANIC）
    if enabled.get("A_deep_dip", True) and regime_state in ("PASS", "ICE_PANIC") and not in_fading:
        core_pullback = (
            (not is_lu)
            and lu10 >= 2
            and ld5 == 0
            and -0.065 <= chg <= 0.045
            and (dist_ma10 is not None and dist_ma10 >= -0.03)
            and (vr is None or vr <= 1.25)
            and (ret5 is not None and ret5 >= 0.03)
        )
        ice_panic_lu = (
            regime_state == "ICE_PANIC"
            and is_lu
            and lu10 >= 2
            and int(feat.get("lu_streak") or 0) <= 4
        )
        if core_pullback or ice_panic_lu:
            score = 64.0 + elastic_delta
            if regime_state == "ICE_PANIC":
                score += 14.0
            if core_pullback:
                score += 8.0
            if lu10 >= 3:
                score += 6.0
            if vr is not None and vr <= 0.90 and not is_lu:
                score += 5.0
            if ma_bull:
                score += 4.0
            dip_lo = float(p.get("a_dip_min_pct", -0.085))
            dip_hi = float(p.get("a_dip_max_pct", -0.040))
            sub_tag = "强核缩量整理·深水反包" if core_pullback else "高标断板·冰点错杀低吸"
            plan = {
                "entry_low_pct": dip_lo,
                "entry_high_pct": dip_hi,
                "target_zone": f"{close * (1 + dip_lo):.2f} ~ {close * (1 + dip_hi):.2f}（{dip_lo*100:.1f}%~{dip_hi*100:.1f}%深水）",
                "key_resistance": round(max(high_10d, close * 1.08), 2),
                "t1_key_level": round(close, 2),
                "tp_pct": float(p.get("a_tp_pct", 0.075)),
                "sl_pct": float(p.get("a_sl_pct", -0.055)),
                "max_hold_days": 1,
                "max_pos_pct": float(cfg.get("max_single_pos_pct", 0.35)),
                "rationale": (
                    f"{sub_tag}（周期:{regime_state}）；近10日{lu10}涨停，次日09:30-11:05深水{dip_lo*100:.1f}%~{dip_hi*100:.1f}%放量承接且主动买占比>54%介入"
                ),
            }
            matches.append(("A_deep_dip", score, plan))

    # 策略 C：多头均线 + MACD 水上缩绿柱 5 日波段（仅 PASS）
    if enabled.get("C_ma_swing", True) and regime_state == "PASS":
        ma20_tol = float(p.get("c_ma20_tol", 0.050))
        near_ma = (
            dist_ma20 is not None
            and -0.015 <= dist_ma20 <= ma20_tol
            and (dist_ma10 is not None and -0.035 <= dist_ma10 <= 0.035)
        )
        if ma_bull and lu20 >= int(p.get("c_min_lu_20d", 1)) and ld5 == 0 and macd_shrink and near_ma and (vr is not None and vr <= 0.90) and -0.045 <= chg <= 0.025:
            score = 66.0 + elastic_delta
            if abs(dist_ma20 or 0.0) <= 0.025:
                score += 6.0
            if vr <= 0.75:
                score += 5.0
            dip_lo = float(p.get("c_dip_min_pct", -0.060))
            dip_hi = float(p.get("c_dip_max_pct", -0.025))
            support_px = round(min(ma10 or close, ma20 or close), 2)
            plan = {
                "entry_low_pct": dip_lo,
                "entry_high_pct": dip_hi,
                "target_zone": f"{max(support_px * 0.985, close * (1 + dip_lo)):.2f} ~ {close * (1 + dip_hi):.2f}（MA10/20缩量回踩）",
                "key_resistance": round(high_20d, 2),
                "t1_key_level": round(ma20 or close * 0.96, 2),
                "tp_pct": float(p.get("c_tp_pct", 0.100)),
                "sl_pct": float(p.get("c_sl_pct", -0.070)),
                "max_hold_days": int(p.get("c_max_hold_days", 5)),
                "max_pos_pct": float(cfg.get("max_single_pos_pct", 0.35)),
                "rationale": (
                    f"多头排列(MA5>10>20>60)+MACD零轴上缩绿柱+缩量({vr:.2f}x)回踩MA20({(dist_ma20 or 0)*100:+.1f}%)，"
                    f"执行5日波段纪律(+10%止盈/-7%硬止损)"
                ),
            }
            matches.append(("C_ma_swing", score, plan))

    # 策略 D：出监管冷却二波启动（PASS/ICE_PANIC） / 退潮防御跷跷板（REDUCE/FREEZE/ICE_PANIC）
    if enabled.get("D_cycle_rot", True):
        d1_cool = (
            regime_state in ("PASS", "ICE_PANIC")
            and lu20 >= int(p.get("d_min_lu_20d", 3))
            and int(p.get("d_cool_days_min", 2)) <= days_since_lu <= int(p.get("d_cool_days_max", 6))
            and ld5 == 0
            and (dist_ma20 is not None and dist_ma20 >= 0.0)
            and (dist_ma5 is not None and -0.035 <= dist_ma5 <= 0.035)
            and -0.035 <= chg <= 0.045
            and (dev10 is None or dev10 < 0.70)
        )
        d2_defensive = (
            regime_state in ("REDUCE", "FREEZE", "ICE_PANIC")
            and is_defensive
            and (dist_ma5 is not None and dist_ma5 >= -0.01)
            and (dist_ma20 is not None and dist_ma20 >= 0.0)
            and 0.005 <= chg <= 0.060
            and (vr is not None and 0.9 <= vr <= 2.1)
        )
        if d1_cool or d2_defensive:
            score = (62.0 if d1_cool else 64.0) + elastic_delta
            if d1_cool and regime_state == "ICE_PANIC":
                score += 10.0
            if d1_cool and lu20 >= 5:
                score += 8.0
            if d2_defensive and regime_state == "FREEZE":
                score += 10.0
            dip_lo = -0.045 if d1_cool else -0.030
            dip_hi = -0.010 if d1_cool else 0.005
            sub_tag = "出监管冷却二波" if d1_cool else "退潮防御跷跷板"
            plan = {
                "entry_low_pct": dip_lo,
                "entry_high_pct": dip_hi,
                "target_zone": f"{close * (1 + dip_lo):.2f} ~ {close * (1 + dip_hi):.2f}（{sub_tag}）",
                "key_resistance": round(max(high_10d, close * 1.08), 2),
                "t1_key_level": round(ma5 or close * 0.98, 2),
                "tp_pct": float(p.get("defensive_climax_chg", 0.075) if d2_defensive else p.get("d_tp_pct", 0.080)),
                "sl_pct": float(p.get("d_sl_pct", -0.055)),
                "max_hold_days": 1 if d2_defensive else int(p.get("d_max_hold_days", 2)),
                "max_pos_pct": 0.25 if d2_defensive else float(cfg.get("max_single_pos_pct", 0.35)),
                "is_defensive": bool(d2_defensive),
                "rationale": (
                    f"{sub_tag}（周期:{regime_state}）；"
                    + (
                        f"近20日{lu20}板冷却{days_since_lu}天释放异动且稳守MA20，深水回踩吸纳博二波"
                        if d1_cool
                        else f"主线承压下防御({sector})抗跌走强，潜伏并于全场一致避险冲高(+7.5%)反手兑现"
                    )
                ),
            }
            matches.append(("D_cycle_rot", score, plan))

    if not matches:
        return None
    matches.sort(key=lambda x: x[1], reverse=True)
    primary_strategy, best_score, plan = matches[0]
    if best_score < min_score:
        return None

    return {
        "code": settings.clean_code(code),
        "name": name,
        "sector": sector or "未知板块",
        "strategy": primary_strategy,
        "strategy_label": STRATEGY_LABELS.get(primary_strategy, primary_strategy),
        "matched_strategies": [m[0] for m in matches],
        "quant_score": round(min(99.0, max(0.0, best_score)), 1),
        "quant_score_no_mv": round(min(99.0, max(0.0, best_score - mv_delta)), 1),
        "score_notes": elastic_notes,
        "circ_mv_yi": round(circ_mv_yi, 1) if circ_mv_yi else None,
        "prev_close": round(close, 2),
        "prev_chg": round(chg * 100.0, 2),
        "lu_5d": lu5,
        "lu_10d": lu10,
        "lu_20d": lu20,
        "vol_ratio": round(vr, 2) if vr is not None else None,
        "ret_10d": round(dev10 * 100.0, 1) if dev10 is not None else None,
        "dev_10d": round(dev10 * 100.0, 1) if dev10 is not None else None,
        "dev_10d_prev": round(dev10_prev * 100.0, 1) if dev10_prev is not None else None,
        "base_roll_next_10d_chg": round(base_roll_next * 100.0, 2) if base_roll_next is not None else None,
        "overhead_pct": round(ov * 100.0, 1),
        "is_double_top": bool(feat.get("is_double_top")),
        "ma5": round(ma5, 2) if ma5 else None,
        "ma10": round(ma10, 2) if ma10 else None,
        "ma20": round(ma20, 2) if ma20 else None,
        "ma_bull": ma_bull,
        "macd_shrink": macd_shrink,
        "entry_low_pct": plan["entry_low_pct"],
        "entry_high_pct": plan["entry_high_pct"],
        "target_zone": plan["target_zone"],
        "key_resistance": plan["key_resistance"],
        "t1_key_level": plan["t1_key_level"],
        "tp_pct": plan["tp_pct"],
        "sl_pct": plan["sl_pct"],
        "max_hold_days": plan["max_hold_days"],
        "max_pos_pct": plan["max_pos_pct"],
        "is_defensive": bool(plan.get("is_defensive", False)),
        "quant_rationale": plan["rationale"],
        "anchors": [],
    }
