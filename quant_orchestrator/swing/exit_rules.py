"""V2.2 盘中 0 延迟出场风控状态机（修复稳封涨停内盘语义反转 + 交易日历过期工作日兜底）。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from . import rules, settings


def count_hold_trade_days(entry_date: str, today: str) -> int:
    """计算从建仓日到今日跨越的 A 股交易日数（P1：日历过期或缺失时回退真实工作日计数，绝不恒返回 1）。"""
    if not entry_date or not today or today <= entry_date:
        return 0
    tdays = settings.load_trade_days()
    if tdays and today <= tdays[-1]:
        between = [d for d in tdays if entry_date < d <= today]
        if between:
            return len(between)
    # 交易日历缺失或已过期时，按周一~周五工作日精确计数
    try:
        d0 = datetime.strptime(entry_date, "%Y-%m-%d").date()
        d1 = datetime.strptime(today, "%Y-%m-%d").date()
        cnt = 0
        cur = d0 + timedelta(days=1)
        while cur <= d1:
            if cur.weekday() < 5:
                cnt += 1
            cur += timedelta(days=1)
        return max(1, cnt)
    except Exception:
        return 1


def evaluate_position_exit(
    pos: dict[str, Any],
    spot: dict[str, Any],
    ticks: list[dict[str, float]],
    today: str,
    hhmm: str,
    cfg: dict,
) -> list[dict[str, Any]]:
    """评估单笔持仓在当前盘中时刻触发的所有新出场警报（每项按 today+alert_key 自动去重）。"""
    if not pos or pos.get("state") != "OPEN" or int(pos.get("remaining_shares", 0)) <= 0:
        return []
    if not spot or not spot.get("最新价"):
        return []

    p = cfg.get("params") or {}
    micro = rules.compute_microstructure(ticks, spot, cfg=cfg)
    px = micro["px"]
    entry_px = float(pos["entry_px"])
    if px <= 0 or entry_px <= 0:
        return []

    pnl_pct = px / entry_px - 1.0
    hold_days = count_hold_trade_days(str(pos.get("entry_date") or ""), today)
    can_sell_today = hold_days >= 1
    already_sent = set(pos.get("alerts_sent") or [])
    strat = str(pos.get("strategy") or "A_deep_dip")
    is_defensive = bool(pos.get("is_defensive"))

    default_sl_pct = (
        float(p.get("c_sl_pct", -0.070)) if strat == "C_ma_swing"
        else (float(p.get("b_sl_pct", -0.065)) if strat == "B_anti_nuke" else float(p.get("hard_stop_loss", -0.055)))
    )
    default_tp_pct = (
        float(p.get("c_tp_pct", 0.100)) if strat == "C_ma_swing"
        else (float(p.get("b_tp_pct", 0.090)) if strat == "B_anti_nuke" else float(p.get("take_profit_target", 0.075)))
    )
    stop_loss_px = float(pos.get("stop_loss_px") or 0) or round(entry_px * (1.0 + default_sl_pct), 2)
    take_profit_px = float(pos.get("take_profit_px") or 0) or round(entry_px * (1.0 + default_tp_pct), 2)
    key_res = float(pos.get("key_resistance") or 0)
    t1_key = float(pos.get("t1_key_level") or 0)
    ma20 = pos.get("ma20")
    max_hold = int(pos.get("max_hold_days") or (5 if strat == "C_ma_swing" else 1))

    alerts: list[dict[str, Any]] = []

    def _emit(key_suffix: str, direction: str, urgency: str, ratio_text: str, reason: str) -> None:
        alert_key = f"{today}:{key_suffix}"
        if alert_key in already_sent:
            return
        alerts.append({
            "alert_key": alert_key,
            "position_id": pos["id"],
            "code": pos["code"],
            "name": pos["name"],
            "sector": pos.get("sector", ""),
            "strategy": strat,
            "direction": direction if can_sell_today else "T0_RISK_INFO",
            "urgency": urgency,
            "action_ratio": ratio_text if can_sell_today else "T+0锁仓仅预警",
            "trigger_reason": reason + ("" if can_sell_today else "（T+0当日受限，准备次日09:25集合竞价核按钮处理）"),
            "trigger_px": round(px, 2),
            "trigger_chg": round(micro["chg"] * 100.0, 2),
            "pnl_pct": round(pnl_pct * 100.0, 2),
            "vwap": round(micro["vwap"], 2),
            "weibi": micro["weibi_ref"],
            "active_buy_ratio": micro["active_buy_ratio"],
            "seal_decay_rate": micro["seal_decay_rate"],
            "hold_days": hold_days,
        })

    # 1. 硬止损（最高优先级）
    if px <= stop_loss_px or pnl_pct <= default_sl_pct:
        _emit(
            "HARD_STOP", "SELL_STOP", "CRITICAL", "清仓100%",
            f"触及硬止损线({stop_loss_px:.2f} / 浮亏{pnl_pct*100:+.2f}%)，严守红线立即止损绝不躺平",
        )
        return alerts

    if not can_sell_today:
        return alerts

    # 2. P0-1 修复：涨停炸板/板松动逃顶 —— 稳封涨停(is_sealed_lu)绝不读内盘占比！
    is_sealed_lu = micro["is_sealed_lu"]
    active_sell_exit = float(p.get("limit_up_active_sell_exit", 0.62))
    hit_lu_today = micro["lu_px"] > 0 and micro["high"] >= micro["lu_px"] - 0.015
    unsealed = hit_lu_today and px < micro["lu_px"] - 0.025
    heavy_active_sell_near_lu = (
        hit_lu_today
        and (not is_sealed_lu)
        and micro["active_flow_valid"]
        and (1.0 - micro["active_buy_ratio"]) >= active_sell_exit
    )
    if unsealed or heavy_active_sell_near_lu:
        sell_pct = (1.0 - micro["active_buy_ratio"]) * 100.0
        frag_txt = "炸板回落" if unsealed else f"板松动且主动卖盘飙至{sell_pct:.0f}%"
        _emit(
            "LU_FRAGILE_EXIT", "SELL_TP", "HIGH", "兑现50%~100%",
            f"触及涨停后{frag_txt}，立即兑现锁定浮盈({pnl_pct*100:+.2f}%)",
        )

    # 3. 防御避险板块一致高潮反手卖
    def_climax = float(p.get("defensive_climax_chg", 0.075))
    if is_defensive and micro["chg"] >= def_climax:
        _emit(
            "DEFENSIVE_CLIMAX", "SELL_TP", "HIGH", "清仓100%",
            f"防御标的日内大涨{micro['chg']*100:+.1f}%触发避险一致高潮，反手止盈离场({pnl_pct*100:+.2f}%)",
        )

    # 4. 预挂前高关键压力位遇阻回落兑现（未稳封涨停）
    if (not is_sealed_lu) and key_res > 0 and micro["high"] >= key_res * 0.992 and px < micro["high"] * 0.988 and pnl_pct >= 0.025:
        _emit(
            "RESISTANCE_TP", "SELL_TP", "HIGH", "兑现50%~100%",
            f"触及预案压力位{key_res:.2f}(日高{micro['high']:.2f})遇阻回落，按计划兑现({pnl_pct*100:+.2f}%)",
        )

    # 5. 目标止盈位达成（未稳封涨停）
    if px >= take_profit_px and not is_sealed_lu:
        _emit(
            "TARGET_TP", "SELL_TP", "HIGH", "兑现50%~100%",
            f"达到目标止盈价{take_profit_px:.2f}(浮盈{pnl_pct*100:+.2f}%)，落袋为安不贪鱼尾",
        )

    # 6. T+1 09:25~09:35 弱开减仓 & 09:45 时间锚点纪律
    t1_open_weak = float(p.get("t1_open_weak_drop", -0.030))
    t1_deadline = str(p.get("t1_deadline", "09:45"))
    if hold_days == 1 and strat != "C_ma_swing":
        if "09:25" <= hhmm <= "09:35":
            if micro["open_gap"] <= t1_open_weak or (t1_key > 0 and micro["open_px"] > 0 and micro["open_px"] < t1_key * 0.995 and pnl_pct < 0):
                _emit(
                    "T1_OPEN_WEAK", "SELL_REDUCE", "HIGH", "先减仓50%",
                    f"T+1 弱势低开({micro['open_gap']*100:+.1f}%, 破关键位{t1_key:.2f})，开盘果断先砍半仓控回撤",
                )
        if hhmm >= t1_deadline and t1_key > 0 and px < t1_key and pnl_pct < 0.015:
            _emit(
                "T1_0945_DEADLINE", "SELL_DISCIPLINE", "HIGH", "清仓/减至底仓",
                f"已过{t1_deadline}时间锚点仍弱于关键位{t1_key:.2f}(当前{px:.2f}, 浮盈{pnl_pct*100:+.2f}%)，不犹豫不幻想立即处理",
            )

    # 7. 策略 C 波段跌破 MA20 生命线止损
    if strat == "C_ma_swing" and ma20 and px < float(ma20) * 0.985 and hhmm >= "09:45":
        _emit(
            "MA20_BREAK", "SELL_STOP", "HIGH", "清仓100%",
            f"波段标的跌破MA20生命线({float(ma20):.2f}→{px:.2f}, 浮盈{pnl_pct*100:+.2f}%)，趋势破坏止损离场",
        )

    # 8. 午后反抽无力破分时均价
    if strat != "C_ma_swing" and hhmm >= "13:15" and micro["chg"] < 0 and px < micro["vwap"] * 0.995 and pnl_pct < 0.010:
        _emit(
            "PM_ZERO_FAIL", "SELL_DISCIPLINE", "MEDIUM", "清仓离场",
            f"午后反抽无力且跌破分时均价({micro['vwap']:.2f})，浮盈{pnl_pct*100:+.2f}%建议落袋/离场",
        )

    # 9. 最大持仓天数到期尾盘兑现（未稳封涨停）
    if hold_days >= max_hold and hhmm >= "14:25" and not is_sealed_lu:
        _emit(
            "HOLD_EXPIRE", "SELL_EXPIRE", "MEDIUM", "尾盘兑现100%",
            f"已达策略最大持仓周期T+{hold_days}(上限{max_hold}日)且未封板，浮盈{pnl_pct*100:+.2f}%尾盘按纪律了结",
        )

    return alerts
