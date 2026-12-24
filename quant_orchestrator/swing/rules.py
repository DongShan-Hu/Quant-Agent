"""V2.2 盘中 0 延迟确定性入场执行引擎（修复涨跌停内外盘语义反转 + 120s大单门槛 + 真实虚拟竞价 + 锚点动量）。

V2.2 审计核心修补：
  1. P0-1 跌停板外盘失真修复：封死跌停板无买一，所有吃货成交会被 L1 统计为 100% 外盘（abr≈1.0），
     故在跌停板上禁用 abr 单独放行，强制校验【初始封单 >= min_seal_peak_lots(1000手) + 递减 >= 18%
     + 吃掉封单金额 >= 150万 + 板块锚点共振】；已撬开开板后回归连续竞价才校验主动买占比；
  2. P0-5 Tick 窗口严格限制 <= 120s，主动成交增量门槛抬高至 min_active_flow_lots(250手，约25~50万)，防散单晃动；
  3. P1 锚点共振增加 VWAP 上方与相对开盘承接确认，避免把“高开+6%跳水至+2%”误判为共振；
  4. P1 集合竞价窗口收紧至不可撤单的 09:20-09:26，并按腾讯 L1 规则优先读取 买一价==卖一价 虚拟撮合价；
  5. P2 策略 B 上限与 entry_high_pct(-6.5%) 严格对齐。
"""
from __future__ import annotations

from typing import Any

from . import market_data


def compute_microstructure(
    ticks: list[dict[str, float]],
    spot: dict[str, Any],
    cfg: dict | None = None,
) -> dict[str, Any]:
    """从单票近 120 秒同交易时段 Tick 队列与实时快照提取 V2.2 真实微结构指标。"""
    p = (cfg or {}).get("params") or {}
    win_sec = float(p.get("tick_window_sec", 120.0))
    min_flow_lots = float(p.get("min_active_flow_lots", 250.0))

    px = float(spot.get("最新价") or 0)
    prev = float(spot.get("昨收") or 0)
    open_px = float(spot.get("今开") or px)
    high = float(spot.get("最高") or px)
    low = float(spot.get("最低") or px)
    ld_px = float(spot.get("跌停价") or (round(prev * 0.90, 2) if prev > 0 else 0))
    lu_px = float(spot.get("涨停价") or (round(prev * 1.10, 2) if prev > 0 else 0))
    vwap = float(spot.get("vwap_est") or px)
    ask1_vol = float(spot.get("卖一量") or 0)
    ask1_px = float(spot.get("卖一价") or 0)
    out_now = float(spot.get("外盘_手") or 0)
    in_now = float(spot.get("内盘_手") or 0)

    chg = (px / prev - 1.0) if prev > 0 else 0.0
    open_gap = (open_px / prev - 1.0) if (prev > 0 and open_px > 0) else 0.0
    rebound_from_low = (px / low - 1.0) if low > 0 else 0.0

    # P0-5：仅保留最近 <= win_sec(120s) 的同日同交易时段 Tick
    recent_ticks = list(ticks or [])
    if recent_ticks and "ts" in recent_ticks[-1]:
        latest_ts = float(recent_ticks[-1]["ts"])
        recent_ticks = [t for t in recent_ticks if (latest_ts - float(t.get("ts", latest_ts))) <= win_sec]

    # 1. 主动买成交占比（需窗口增量 >= min_active_flow_lots，且标注是否处于涨跌停失真态）
    at_limit_down = bool(ld_px > 0 and px <= ld_px + 0.015)
    is_sealed_lu = bool(lu_px > 0 and px >= lu_px - 0.01)
    active_buy_ratio = float(spot.get("cum_active_buy_ratio") or 0.5)
    flow_delta_lots = 0.0
    active_flow_valid = False
    if len(recent_ticks) >= 2:
        ref = recent_ticks[0]
        d_out = max(0.0, out_now - float(ref.get("out_vol", out_now)))
        d_in = max(0.0, in_now - float(ref.get("in_vol", in_now)))
        flow_delta_lots = d_out + d_in
        if flow_delta_lots >= min_flow_lots:
            active_buy_ratio = d_out / flow_delta_lots
            active_flow_valid = True
    elif (out_now + in_now) >= min_flow_lots * 4.0:
        # 尚无窗口增量时允许用累计内外盘作弱参考，但不计为强窗口验证
        active_flow_valid = False

    # 2. 跌停封单递减速率 + 初始峰量 + 真实吃单金额（防百手小封单假撤单误触发）
    was_at_ld = any(float(t.get("px", 9999)) <= ld_px + 0.02 for t in recent_ticks) if (recent_ticks and ld_px > 0) else False
    seal_decay_rate = 0.0
    seal_peak_lots = 0.0
    seal_eaten_yuan = 0.0
    if ld_px > 0 and (at_limit_down or was_at_ld):
        ld_ask_vols = [
            float(t.get("ask1_vol", 0))
            for t in recent_ticks
            if float(t.get("px", 9999)) <= ld_px + 0.02 and float(t.get("ask1_vol", 0)) > 0
        ]
        if ld_ask_vols:
            seal_peak_lots = max(ld_ask_vols)
            if seal_peak_lots > 0:
                if not at_limit_down and px > ld_px + 0.015:
                    seal_decay_rate = 1.0
                    eaten_lots = seal_peak_lots
                else:
                    eaten_lots = max(0.0, seal_peak_lots - ask1_vol)
                    seal_decay_rate = eaten_lots / seal_peak_lots
                seal_eaten_yuan = eaten_lots * 100.0 * ld_px
        elif not at_limit_down and was_at_ld:
            seal_decay_rate = 1.0

    is_dead_sealed_ld = bool(at_limit_down and high <= ld_px + 0.015 and seal_decay_rate < 0.10)

    return {
        "px": round(px, 3),
        "prev": round(prev, 3),
        "open_px": round(open_px, 3),
        "high": round(high, 3),
        "low": round(low, 3),
        "vwap": round(vwap, 3),
        "chg": round(chg, 5),
        "open_gap": round(open_gap, 5),
        "rebound_from_low": round(rebound_from_low, 5),
        "lu_px": round(lu_px, 3),
        "ld_px": round(ld_px, 3),
        "is_sealed_lu": is_sealed_lu,
        "at_limit_down": at_limit_down,
        "is_dead_sealed_ld": is_dead_sealed_ld,
        "active_buy_ratio": round(active_buy_ratio, 4),
        "active_flow_valid": active_flow_valid,
        "flow_delta_lots": round(flow_delta_lots, 1),
        "seal_decay_rate": round(seal_decay_rate, 4),
        "seal_peak_lots": round(seal_peak_lots, 1),
        "seal_eaten_yuan": round(seal_eaten_yuan, 1),
        "weibi_ref": round(float(spot.get("委比") or 0.0), 4),
        "ask1_px": ask1_px,
        "ask1_vol": ask1_vol,
    }


def evaluate_anchor_resonance(
    anchors: list[dict[str, Any]],
    live_spots: dict[str, dict[str, Any]],
    min_rebound: float = 0.025,
) -> tuple[int, str]:
    """P1：评估同板块核心锚点股真实共振（排除高开+6%一路跳水至+2%的伪强票）。"""
    if not anchors:
        return 0, "无预设板块锚点"
    rebound_cnt = 0
    parts: list[str] = []
    for a in anchors[:3]:
        c = str(a.get("code") or "")
        nm = str(a.get("name") or c)
        sp = live_spots.get(c)
        if not sp or not sp.get("最新价"):
            continue
        px = float(sp["最新价"])
        prev = float(sp.get("昨收") or px)
        op = float(sp.get("今开") or px)
        low = float(sp.get("最低") or px)
        vwap = float(sp.get("vwap_est") or px)
        chg = (px / prev - 1.0) if prev > 0 else 0.0
        reb = (px / low - 1.0) if low > 0 else 0.0
        above_vwap = px >= vwap * 0.995
        not_diving_from_open = (op <= 0) or (px >= op * 0.985)
        strong = (reb >= min_rebound and above_vwap) or (chg >= 0.015 and above_vwap and not_diving_from_open)
        if strong:
            rebound_cnt += 1
        tag = "⚡共振" if strong else ("高开回落" if chg >= 0.015 else "偏弱")
        parts.append(f"{nm}({chg*100:+.1f}%/低回+{reb*100:.1f}% {tag})")
    return rebound_cnt, (" | ".join(parts) if parts else "锚点暂无实时行情")


def suggest_order_size(
    entry_px: float,
    item: dict[str, Any],
    open_positions: list[dict[str, Any]],
    cfg: dict,
) -> tuple[int, float]:
    """按 10万~30万账户资金与剩余可用额度计算整百股建议股数与金额。"""
    if entry_px <= 0:
        return 0, 0.0
    cap = float(cfg.get("account_capital", 200_000.0))
    used_amt = sum(float(p.get("entry_px", 0)) * int(p.get("remaining_shares", 0)) for p in open_positions)
    avail = max(0.0, cap - used_amt)
    max_pct = min(
        float(item.get("max_pos_pct") or cfg.get("max_single_pos_pct", 0.35)),
        float(cfg.get("hard_max_single_pos_pct", 0.40)),
    )
    target_amt = min(cap * max_pct, avail)
    if target_amt < entry_px * 100.0:
        return 0, 0.0
    lots = int(target_amt // (entry_px * 100.0))
    shares = lots * 100
    return shares, round(shares * entry_px, 2)


def evaluate_intraday_entry(
    item: dict[str, Any],
    spot: dict[str, Any],
    ticks: list[dict[str, float]],
    live_spots: dict[str, dict[str, Any]],
    open_positions: list[dict[str, Any]],
    regime_state: str,
    hhmm: str,
    cfg: dict,
) -> dict[str, Any] | None:
    """盘中 0 延迟入场评估（V2.2 审计修补版）。"""
    if not item or not spot or str(item.get("status", "ACTIVE")) != "ACTIVE":
        return None
    if str(item.get("ai_verdict") or "") == "REJECT":
        return None

    p = cfg.get("params") or {}
    code = str(item["code"])
    sector = str(item.get("sector") or "")
    strat = str(item.get("strategy") or "A_deep_dip")
    is_defensive = bool(item.get("is_defensive"))

    # 1. 硬防线：14:35 后严禁一切无计划尾盘新开仓
    if hhmm >= str(p.get("no_new_buy_after", "14:35")):
        return None

    # 2. 硬防线：周期门禁 FREEZE 禁开非防御进攻仓
    if regime_state == "FREEZE" and not is_defensive:
        return None

    # 3. 集合竞价提醒窗（09:20 ~ 09:26 不可撤单窗，优先取 买一==卖一 虚拟撮合价）
    auc_start = str(p.get("auction_check_start", "09:20"))
    auc_end = str(p.get("auction_check_end", "09:26"))
    if auc_start <= hhmm <= auc_end:
        prev = float(spot.get("昨收") or item.get("prev_close") or 0)
        auc_px = market_data.extract_auction_price(spot, hhmm)
        if prev <= 0 or auc_px <= 0:
            return None
        auc_gap = auc_px / prev - 1.0
        if auc_gap >= 0.030:
            return {
                "code": code, "name": item["name"], "sector": sector, "strategy": strat,
                "direction": "AUCTION_SKIP",
                "trigger_reason": f"不可撤单竞价高开{auc_gap*100:+.1f}%({auc_px:.2f})超+3%安全垫，严禁追高",
                "trigger_px": round(auc_px, 2), "trigger_chg": round(auc_gap * 100.0, 2),
                "vwap": round(auc_px, 2), "weibi": float(spot.get("委比") or 0.0),
                "active_buy_ratio": 0.5, "seal_decay_rate": 0.0,
                "anchor_status": "竞价阶段", "suggested_lots": 0, "suggested_amt": 0.0,
            }
        if float(item.get("entry_low_pct", -0.085)) <= auc_gap <= float(item.get("entry_high_pct", -0.040)):
            return {
                "code": code, "name": item["name"], "sector": sector, "strategy": strat,
                "direction": "AUCTION_READY",
                "trigger_reason": f"不可撤单竞价落入深水区({auc_gap*100:+.1f}%, {auc_px:.2f})，开盘观察承接",
                "trigger_px": round(auc_px, 2), "trigger_chg": round(auc_gap * 100.0, 2),
                "vwap": round(auc_px, 2), "weibi": float(spot.get("委比") or 0.0),
                "active_buy_ratio": 0.5, "seal_decay_rate": 0.0,
                "anchor_status": "竞价阶段", "suggested_lots": 0, "suggested_amt": 0.0,
            }
        return None

    micro = compute_microstructure(ticks, spot, cfg=cfg)
    px = micro["px"]
    if px <= 0 or micro["prev"] <= 0:
        return None

    # 4. 交易时段窗口检查
    win_start = str(p.get("entry_window_start", "09:30"))
    win_end = str(p.get("entry_window_end", "11:05"))
    pm_end = str(p.get("pm_entry_end", "14:30"))
    in_am = (win_start <= hhmm <= win_end)
    in_pm_planned = bool(p.get("allow_pm_planned_dip", True)) and ("13:00" <= hhmm <= pm_end) and strat in ("A_deep_dip", "C_ma_swing")
    if not (in_am or in_pm_planned):
        return None

    # 5. 仓位/集中度硬防线 & 禁止浅跌加仓
    if any(pos.get("code") == code for pos in open_positions):
        return None
    if len(open_positions) >= int(cfg.get("max_positions", 3)):
        return None
    if sector and sector != "未知板块":
        if sum(1 for pos in open_positions if pos.get("sector") == sector) >= int(cfg.get("max_same_sector_pos", 2)):
            return None

    if micro["is_dead_sealed_ld"] or micro["is_sealed_lu"]:
        return None

    min_abr = float(p.get("min_active_buy_ratio", 0.54))
    min_decay = float(p.get("min_seal_decay_ratio", 0.18))
    min_seal_peak = float(p.get("min_seal_peak_lots", 1000.0))
    min_seal_eaten = float(p.get("min_seal_eaten_yuan", 1_500_000.0))
    anchor_reb_min = float(p.get("b_anchor_min_rebound", 0.025))
    anchor_cnt, anchor_text = evaluate_anchor_resonance(item.get("anchors") or [], live_spots, min_rebound=anchor_reb_min)

    entry_lo = float(item.get("entry_low_pct", -0.085))
    entry_hi = float(item.get("entry_high_pct", -0.040))
    chg = micro["chg"]
    reb = micro["rebound_from_low"]
    abr = micro["active_buy_ratio"]
    abr_ok = micro["active_flow_valid"] and (abr >= min_abr)
    decay = micro["seal_decay_rate"]
    vwap = micro["vwap"]
    reason = ""

    if strat == "A_deep_dip":
        if micro["open_gap"] > float(p.get("a_max_open_gap", 0.025)):
            return None
        if not (entry_lo <= chg <= entry_hi) or micro["at_limit_down"]:
            return None
        if reb >= 0.006 and (abr_ok or (px >= vwap * 0.992 and abr >= 0.50)):
            reason = (
                f"A·深水分歧企稳({chg*100:+.1f}%, 回勾+{reb*100:.1f}%, "
                f"近2分主动买{abr*100:.0f}%/{micro['flow_delta_lots']:.0f}手, 均价{vwap:.2f})"
            )

    elif strat == "B_anti_nuke":
        # P2：与预案 entry_high_pct(-6.5%) 严格一致
        if chg > entry_hi:
            return None
        if micro["at_limit_down"]:
            # P0-1 修复：跌停板上外盘恒接近 100%，禁用 abr，强制校验真实封单规模+递减速率+吃单金额+锚点共振！
            genuine_pry = (
                micro["seal_peak_lots"] >= min_seal_peak
                and decay >= min_decay
                and micro["seal_eaten_yuan"] >= min_seal_eaten
                and anchor_cnt >= 1
            )
            if genuine_pry:
                reason = (
                    f"B·压异动地板吃单撬板({chg*100:+.1f}%, 峰封{micro['seal_peak_lots']:.0f}手→递减{decay*100:.0f}%/"
                    f"吃单{micro['seal_eaten_yuan']/1e4:.0f}万, 锚点共振{anchor_cnt}家)"
                )
        else:
            # 已撬开跌停进入连续竞价：内外盘恢复语义，要求主动买有效确认 + (锚点共振或低点拉起>=1.5%)
            if abr_ok and (anchor_cnt >= 1 or reb >= 0.015):
                reason = (
                    f"B·压异动撬板开板承接({chg*100:+.1f}%, 回勾+{reb*100:.1f}%, "
                    f"主动买{abr*100:.0f}%/{micro['flow_delta_lots']:.0f}手, 锚点共振{anchor_cnt}家)"
                )

    elif strat == "C_ma_swing":
        if micro["open_gap"] > 0.015:
            return None
        if not (entry_lo <= chg <= entry_hi) or micro["at_limit_down"]:
            return None
        ma20 = item.get("ma20")
        if ma20 and px < float(ma20) * 0.985:
            return None
        if reb >= 0.005 and micro["active_flow_valid"] and abr >= max(0.50, min_abr - 0.02):
            reason = (
                f"C·多头均线回踩承接({chg*100:+.1f}%, 主动买{abr*100:.0f}%/{micro['flow_delta_lots']:.0f}手, "
                f"MA20={ma20}, 5日波段纪律)"
            )

    elif strat == "D_cycle_rot":
        if is_defensive:
            if entry_lo <= chg <= 0.020 and px >= vwap * 0.995 and (abr_ok or (micro["active_flow_valid"] and abr >= 0.52)):
                reason = f"D·退潮防御潜伏({sector} {chg*100:+.1f}%, 均价上方承接, 主动买{abr*100:.0f}%)"
        else:
            if entry_lo <= chg <= entry_hi and (not micro["at_limit_down"]) and reb >= 0.005 and abr_ok:
                reason = f"D·出监管二波低吸({chg*100:+.1f}%, 回勾+{reb*100:.1f}%, 主动买{abr*100:.0f}%)"

    if not reason:
        return None

    shares, amt = suggest_order_size(px, item, open_positions, cfg)
    return {
        "code": code,
        "name": item["name"],
        "sector": sector,
        "strategy": strat,
        "direction": "BUY",
        "trigger_reason": reason,
        "trigger_px": round(px, 2),
        "trigger_chg": round(chg * 100.0, 2),
        "vwap": round(vwap, 2),
        "weibi": micro["weibi_ref"],
        "active_buy_ratio": round(abr, 4),
        "seal_decay_rate": round(decay, 4),
        "anchor_status": anchor_text,
        "suggested_lots": shares,
        "suggested_amt": amt,
    }
