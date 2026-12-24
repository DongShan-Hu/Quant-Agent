"""持仓陪跑「先挂再纠正」动态出场算子（D-030 完整版）。

设计原则：
  1. 100% 纯规则确定性状态机，零 LLM 延迟（每 3 秒随行情推送刷新，不阻塞、不耗 token）；
  2. 只监听与给出精确改挂/追踪/出场提醒，绝不自动连券商下单；
  3. 严格按状态跃迁单次提醒（notified_events 去重），绝不每 3 秒刷屏；
  4. 所有状态通过 `serialize_meta()` / `restore_meta()` 持久化到 SQLite，进程重启不丢失最高浮盈、保本位与实际挂单价。

四种盘中动态纠偏情景：
  - 情景 A · 保本锁定（PROTECT_ARMED）：浮盈 >= max(0.45%, 65%×TP) 后，将防守线从原硬止损上移至
    真实保本微盈位（fill ± max(real_cost + 0.10%, 0.25%)），回落触及即推送「撤原挂单按现价保本落袋」；
  - 情景 B · 冲高受阻微调（AMEND_NEAR_HIGH）：最高浮盈已达目标 >= 75%（距预挂价仅差几分钱），
    连续 >= 3 分钟未再创新高且动能转弱时，推送「建议撤原挂单，微调贴盘口价主动落袋」；
  - 情景 C · 强脉冲转追踪（OFFER_TRAIL → TRAILING）：价格逼近预挂价（<= 0.20%）且 3 分钟脉冲、
    量价与锚点同向加速时，推送「可撤原挂单点【转移动追踪】」；用户确认转追踪后不封顶，最高点回吐
    0.25%（低波）/ 0.30%（标准）再触发移动止盈；
  - 情景 D · 弱势久盘降级（DEGRADE_WEAK）：持仓 >= 45 分钟从未触达保本激活线、仍处浮亏且受压于
    分时均线且板块锚点转差时，建议把预挂价下调至保本微盈/均线位，遇反抽优先平推离场。
"""
from __future__ import annotations

import json
from datetime import datetime

from . import costs

STAGE_LABELS = {
    "PREHANG": "预挂盯盘",
    "PROTECTED": "已锁保本",
    "STALL_AMEND": "冲高受阻·建议改挂",
    "STRONG_TRAIL_OFFER": "强脉冲·可转追踪",
    "TRAILING": "移动止盈追踪中",
    "WEAK_DEGRADE": "偏弱久盘·建议降级",
    "EXIT_PENDING": "待确认已平仓",
}


def fmt_lots_shares(shares: int | None) -> str:
    """将股数格式化为 A 股习惯的「X手(Y股)」。"""
    if not shares:
        return "默认仓位"
    sh = int(shares)
    if sh > 0 and sh % 100 == 0:
        return f"{sh // 100}手({sh}股)"
    return f"{sh}股"


def breakeven_price_for(
    fill: float,
    side: str,
    cost_pct: float,
    cfg: dict | None = None,
    code: str | None = None,
) -> float | None:
    """按统一规则计算真实保本微盈价（供信号入场前预览与持仓陪跑共用）。"""
    if not fill or float(fill) <= 0:
        return None
    be_buf = float((cfg or {}).get("exit_breakeven_buffer", 0.0010))
    be_pct = max(float(cost_pct or 0.0) + be_buf, 0.0025)
    return _price_from_fav(float(fill), be_pct, side == "BUY_T", code)


def _fmt_px(px: float | None, code: str | None = None) -> str:
    if px is None:
        return "--"
    dec = costs.tick_decimals(code)
    return f"{float(px):.{dec}f}"


def _parse_ts(val: str | None) -> datetime | None:
    if not val:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(str(val).strip()[:19], fmt)
        except ValueError:
            continue
    return None


def _book_bid_ratio(quote: dict | None) -> tuple[float | None, float | None, float | None]:
    """返回 (bid_ratio, bid1_px, ask1_px)。"""
    if not isinstance(quote, dict):
        return None, None, None
    book = quote.get("五档") or {}
    bids = book.get("买") or []
    asks = book.get("卖") or []
    b1 = float(bids[0][0]) if bids and bids[0][0] else None
    a1 = float(asks[0][0]) if asks and asks[0][0] else None
    try:
        bsum = sum(float(v or 0) for _, v in bids[:3])
        asum = sum(float(v or 0) for _, v in asks[:3])
        ratio = (bsum / (bsum + asum)) if (bsum + asum) > 0 else None
    except (TypeError, ValueError):
        ratio = None
    return ratio, b1, a1


def _fav_pct(fill: float, price: float, buy: bool) -> float:
    if fill <= 0 or price <= 0:
        return 0.0
    return (price / fill - 1.0) if buy else (1.0 - price / fill)


def _price_from_fav(fill: float, fav: float, buy: bool, code: str | None = None) -> float:
    raw = fill * (1.0 + fav) if buy else fill * (1.0 - fav)
    return costs.round_price(raw, code)


def _is_strong_impulse(buy: bool, row: dict | None, bid_ratio: float | None) -> bool:
    """判断逼近预挂价时是否处于强劲单边脉冲（用于情景 C 提示可转移动追踪）。"""
    if not isinstance(row, dict) or not row:
        return False
    try:
        speed3 = float(row.get("speed3")) if row.get("speed3") is not None else None
        rsi = float(row.get("rsi")) if row.get("rsi") is not None else None
        e_speed5 = float(row.get("e_speed5")) if row.get("e_speed5") is not None else None
        e_corr = float(row.get("e_corr")) if row.get("e_corr") is not None else None
    except (TypeError, ValueError):
        return False
    if speed3 is None:
        return False
    decoupled_etf = (e_corr is not None and e_corr < 0.25)
    if buy:
        speed_ok = speed3 >= 0.0025
        power_ok = (rsi is not None and rsi >= 60.0) or (bid_ratio is not None and bid_ratio >= 0.55)
        anchor_ok = decoupled_etf or e_speed5 is None or e_speed5 >= -0.001
        return speed_ok and power_ok and anchor_ok
    speed_ok = speed3 <= -0.0025
    power_ok = (rsi is not None and rsi <= 40.0) or (bid_ratio is not None and bid_ratio <= 0.45)
    anchor_ok = decoupled_etf or e_speed5 is None or e_speed5 <= 0.001
    return speed_ok and power_ok and anchor_ok


def _is_stalling_fading(buy: bool, row: dict | None, bid_ratio: float | None,
                        fav_pct: float, peak_fav_pct: float) -> bool:
    """冲高/深探停滞且出现动能衰减确认（用于情景 B 微调改挂）。"""
    # 必须已经从高点有轻微回撤（>= 0.08%），避免还在拉升途中误报停滞
    if peak_fav_pct - fav_pct < 0.0008:
        return False
    if not isinstance(row, dict) or not row:
        return peak_fav_pct - fav_pct >= 0.0015
    try:
        speed3 = float(row.get("speed3")) if row.get("speed3") is not None else None
        rsi = float(row.get("rsi")) if row.get("rsi") is not None else None
    except (TypeError, ValueError):
        speed3, rsi = None, None
    if buy:
        return (
            (speed3 is not None and speed3 <= 0.0)
            or (rsi is not None and rsi < 55.0)
            or (bid_ratio is not None and bid_ratio < 0.48)
        )
    return (
        (speed3 is not None and speed3 >= 0.0)
        or (rsi is not None and rsi > 45.0)
        or (bid_ratio is not None and bid_ratio > 0.52)
    )


def _is_weak_deteriorating(buy: bool, price: float, row: dict | None) -> bool:
    """久盘偏弱 + 受压于均线 + 锚点恶化（用于情景 D 降级改挂至保本位）。"""
    if not isinstance(row, dict) or not row:
        return False
    try:
        vwap = float(row.get("vwap")) if row.get("vwap") is not None else None
        e_chg = float(row.get("e_chg")) if row.get("e_chg") is not None else None
        l_speed3 = float(row.get("l_speed3")) if row.get("l_speed3") is not None else None
        e_corr = float(row.get("e_corr")) if row.get("e_corr") is not None else None
    except (TypeError, ValueError):
        return False
    if vwap is None or vwap <= 0:
        return False
    decoupled = (e_corr is not None and e_corr < 0.25)
    if buy:
        below_vwap = price < vwap
        anchor_bad = decoupled or ((e_chg is not None and e_chg < -0.003) or (l_speed3 is not None and l_speed3 < -0.002))
        return below_vwap and anchor_bad
    above_vwap = price > vwap
    anchor_bad = decoupled or ((e_chg is not None and e_chg > 0.003) or (l_speed3 is not None and l_speed3 > 0.002))
    return above_vwap and anchor_bad


def _arm_pct_for(side: str, base_tp: float, cfg: dict | None) -> float:
    """D-045：正/倒 T 统一高门槛保本激活（B85/S85，85%×TP / 最低 0.60%），在保留大亏保护的同时减少毛刺震飞止盈利润。"""
    c = cfg or {}
    buy = side == "BUY_T"
    if buy:
        arm_ratio = float(c.get("exit_arm_tp_ratio_buy", c.get("exit_arm_tp_ratio", 0.85)))
        arm_min = float(c.get("exit_arm_min_pct_buy", c.get("exit_arm_min_pct", 0.0060)))
    else:
        arm_ratio = float(c.get("exit_arm_tp_ratio_sell", c.get("exit_arm_tp_ratio", 0.85)))
        arm_min = float(c.get("exit_arm_min_pct_sell", c.get("exit_arm_min_pct", 0.0060)))
    return min(max(arm_min, base_tp * arm_ratio), max(arm_min, base_tp * 0.92))


def init_position_state(
    sid: int,
    code: str,
    side: str,
    op: str | None,
    fill: float,
    shares: int | None,
    target: float,
    stop: float,
    cost_pct: float,
    cfg: dict,
    now: datetime,
    *,
    hang_price: float | None = None,
    tp_sl_tier: str = "standard",
) -> dict:
    """确认成交时初始化完整持仓陪跑状态。"""
    buy = side == "BUY_T"
    fill_r = costs.round_price(fill, code)
    target_r = costs.round_price(target, code)
    stop_r = costs.round_price(stop, code)
    hang_r = costs.round_price(hang_price if (hang_price and float(hang_price) > 0) else target_r, code)
    base_tp = max(0.003, abs(target_r / fill_r - 1.0)) if fill_r > 0 else 0.011
    base_sl = max(0.003, abs(stop_r / fill_r - 1.0)) if fill_r > 0 else 0.015

    be_buf = float(cfg.get("exit_breakeven_buffer", 0.0010))
    be_pct = max(float(cost_pct) + be_buf, 0.0025)
    be_px = _price_from_fav(fill_r, be_pct, buy, code)

    arm_pct = _arm_pct_for(side, base_tp, cfg)

    trail_drop = (
        float(cfg.get("exit_trail_drop_low_amp", 0.0025))
        if tp_sl_tier == "low_amp"
        else float(cfg.get("exit_trail_drop_standard", 0.0030))
    )
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    act = "卖出" if buy else "买回"
    return {
        "id": sid,
        "code": code,
        "side": side,
        "op": op,
        "fill": fill_r,
        "fill_at": now_str,
        "shares": shares,
        "target": hang_r,
        "orig_target": target_r,
        "hang_price": hang_r,
        "stop": stop_r,
        "active_stop": stop_r,
        "cost_pct": float(cost_pct),
        "breakeven_pct": round(be_pct, 6),
        "breakeven_price": be_px,
        "arm_pct": round(arm_pct, 6),
        "base_tp": round(base_tp, 6),
        "base_sl": round(base_sl, 6),
        "trail_drop": round(trail_drop, 6),
        "tp_sl_tier": tp_sl_tier,
        "mode": "prehang",
        "stage": "PREHANG",
        "stage_label": STAGE_LABELS["PREHANG"],
        "breakeven_armed": False,
        "trail_stop": None,
        "peak_price": fill_r,
        "peak_fav_pct": 0.0,
        "peak_at": now_str,
        "suggested_hang": None,
        "advice_code": "WAIT_PREHANG",
        "advice_text": (
            f"建议先在券商预挂限价{act}单 ¥{_fmt_px(hang_r, code)}（0滑点）；"
            f"浮盈达 +{arm_pct:.2%} 自动锁定保本位 ¥{_fmt_px(be_px, code)}"
        ),
        "notified_events": [],
        "exit_history": [
            {"t": now.strftime("%H:%M:%S"), "event": "INIT",
             "text": f"预挂 ¥{_fmt_px(hang_r, code)} · 保本线 ¥{_fmt_px(be_px, code)} · 止损 ¥{_fmt_px(stop_r, code)}"}
        ],
    }


def ensure_position_fields(pos: dict, cfg: dict, code: str | None = None,
                           tp_sl_tier: str = "standard", now: datetime | None = None) -> dict:
    """兼容旧持仓字典与历史测试构造：原地补全动态出场算子所需字段，不覆盖已有状态。"""
    if not isinstance(pos, dict):
        return pos
    c = code or pos.get("code") or ""
    fill = float(pos.get("fill") or pos.get("entry_price") or 0.0)
    target = float(pos.get("target") or fill)
    stop = float(pos.get("stop") or fill)
    side = pos.get("side") or "BUY_T"
    cost_pct = float(pos.get("cost_pct") if pos.get("cost_pct") is not None else costs.round_trip_pct(cfg, fill, pos.get("shares"), code=c))
    if "breakeven_price" not in pos or "mode" not in pos or "hang_price" not in pos:
        base = init_position_state(
            sid=int(pos.get("id") or 0), code=c, side=side, op=pos.get("op"),
            fill=fill, shares=pos.get("shares"), target=target, stop=stop,
            cost_pct=cost_pct, cfg=cfg, now=now or datetime.now(),
            hang_price=pos.get("hang_price") or target, tp_sl_tier=tp_sl_tier,
        )
        for k, v in base.items():
            pos.setdefault(k, v)
    pos.setdefault("notified_events", [])
    pos.setdefault("exit_history", [])
    pc = pos.get("pending_close")
    if isinstance(pc, dict) and pc.get("reason"):
        pos["stage"] = "EXIT_PENDING"
        pos["stage_label"] = f"待确认平仓 · {pc['reason']}"
    else:
        pos["stage_label"] = STAGE_LABELS.get(pos.get("stage") or "PREHANG", "预挂盯盘")
    return pos


def serialize_meta(pos: dict) -> str:
    """序列化动态出场状态为紧凑 JSON，写入 signals.exit_meta_json。"""
    keys = (
        "_kind", "is_reference", "ref_status", "ref_result", "ref_close_price", "ref_close_at",
        "code", "fill_at", "orig_target", "hang_price", "active_stop",
        "breakeven_pct", "breakeven_price", "arm_pct", "base_tp", "base_sl",
        "trail_drop", "tp_sl_tier", "mode", "stage", "breakeven_armed",
        "trail_stop", "peak_price", "peak_fav_pct", "peak_at",
        "suggested_hang", "advice_code", "advice_text", "notified_events",
        "exit_history", "overnight_notified", "overnight_stop", "pending_close",
    )
    payload = {k: pos[k] for k in keys if k in pos}
    if "exit_history" in payload and isinstance(payload["exit_history"], list):
        payload["exit_history"] = payload["exit_history"][-20:]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def restore_meta(pos: dict, raw_json: str | None, cfg: dict, code: str | None = None,
                 tp_sl_tier: str = "standard", now: datetime | None = None) -> dict:
    """从 signals.exit_meta_json 恢复动态出场状态；损坏或为空时优雅降级补全。"""
    if raw_json:
        try:
            data = json.loads(raw_json)
            if isinstance(data, dict):
                pos.update(data)
        except (ValueError, TypeError):
            pass
    return ensure_position_fields(pos, cfg, code=code, tp_sl_tier=tp_sl_tier, now=now)


def apply_hang_price(pos: dict, new_hang: float, now: datetime) -> tuple[bool, str]:
    """用户同步券商实际挂单价（先挂后改挂）。"""
    code = pos.get("code")
    fill = float(pos.get("fill") or 0.0)
    stop = float(pos.get("stop") or 0.0)
    buy = pos.get("side") == "BUY_T"
    if not new_hang or float(new_hang) <= 0:
        return False, "挂单价格必须大于 0"
    px = costs.round_price(float(new_hang), code)
    if buy and stop > 0 and px <= stop:
        return False, f"正T卖单挂价 ¥{_fmt_px(px, code)} 不能低于止损价 ¥{_fmt_px(stop, code)}"
    if (not buy) and stop > 0 and px >= stop:
        return False, f"倒T买回挂价 ¥{_fmt_px(px, code)} 不能高于止损价 ¥{_fmt_px(stop, code)}"
    old_hang = pos.get("hang_price") or pos.get("target")
    pos["hang_price"] = px
    pos["target"] = px
    pos["mode"] = "prehang"
    pos["trail_stop"] = None
    pos["suggested_hang"] = None
    if pos.get("breakeven_armed"):
        pos["stage"] = "PROTECTED"
        pos["active_stop"] = pos.get("breakeven_price") or stop
    else:
        pos["stage"] = "PREHANG"
        pos["active_stop"] = stop
    pos["stage_label"] = STAGE_LABELS[pos["stage"]]
    new_tp = abs(px / fill - 1.0) if fill > 0 else 0.0
    pos["advice_code"] = "PROTECT_ARMED" if pos.get("breakeven_armed") else "WAIT_PREHANG"
    pos["advice_text"] = (
        f"已同步券商挂单价 ¥{_fmt_px(px, code)}（目标 +{new_tp:.2%}），"
        f"防守线 ¥{_fmt_px(pos['active_stop'], code)}"
    )
    hist = pos.setdefault("exit_history", [])
    hist.append({
        "t": now.strftime("%H:%M:%S"),
        "event": "HANG_SYNC",
        "text": f"挂单价 ¥{_fmt_px(old_hang, code)} → ¥{_fmt_px(px, code)}",
    })
    return True, "ok"


def set_mode(pos: dict, mode: str, now: datetime, hang_price: float | None = None,
             current_price: float | None = None) -> tuple[bool, str]:
    """在 prehang（预挂限价）与 trailing（移动止盈追踪）间切换。"""
    m = str(mode or "").strip().lower()
    if m not in ("prehang", "trailing"):
        return False, "模式仅支持 prehang 或 trailing"
    code = pos.get("code")
    fill = float(pos.get("fill") or 0.0)
    buy = pos.get("side") == "BUY_T"
    if m == "prehang":
        if hang_price is not None:
            return apply_hang_price(pos, float(hang_price), now)
        pos["mode"] = "prehang"
        pos["trail_stop"] = None
        pos["stage"] = "PROTECTED" if pos.get("breakeven_armed") else "PREHANG"
        pos["stage_label"] = STAGE_LABELS[pos["stage"]]
        pos["active_stop"] = pos.get("breakeven_price") if pos.get("breakeven_armed") else pos.get("stop")
        pos["advice_code"] = "PROTECT_ARMED" if pos.get("breakeven_armed") else "WAIT_PREHANG"
        pos["advice_text"] = f"已切回预挂限价模式：盯紧挂单价 ¥{_fmt_px(pos.get('hang_price'), code)}"
        pos.setdefault("exit_history", []).append({
            "t": now.strftime("%H:%M:%S"), "event": "MODE_PREHANG",
            "text": f"切回预挂模式（¥{_fmt_px(pos.get('hang_price'), code)}）",
        })
        return True, "ok"

    # 切入移动止盈追踪模式（不封顶）
    if current_price and float(current_price) > 0:
        cur_fav = _fav_pct(fill, float(current_price), buy)
        if cur_fav > float(pos.get("peak_fav_pct") or 0.0):
            pos["peak_fav_pct"] = cur_fav
            pos["peak_price"] = costs.round_price(float(current_price), code)
            pos["peak_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
    peak_fav = float(pos.get("peak_fav_pct") or 0.0)
    be_pct = float(pos.get("breakeven_pct") or 0.0025)
    base_tp = float(pos.get("base_tp") or 0.011)
    trail_drop = float(pos.get("trail_drop") or 0.0030)
    if peak_fav >= be_pct:
        pos["breakeven_armed"] = True
        floor_pct = max(be_pct, base_tp - 0.0010) if peak_fav >= base_tp else be_pct
        trail_pct = max(floor_pct, peak_fav - trail_drop)
        t_stop = _price_from_fav(fill, trail_pct, buy, code)
        pos["trail_stop"] = t_stop
        pos["active_stop"] = t_stop
    else:
        # 尚未盈利到保本位就主动开追踪：先守硬止损，一旦到达保本位自动开始上移
        pos["trail_stop"] = None
        pos["active_stop"] = pos.get("stop")
    pos["mode"] = "trailing"
    pos["stage"] = "TRAILING"
    pos["stage_label"] = STAGE_LABELS["TRAILING"]
    pos["suggested_hang"] = None
    pos["advice_code"] = "TRAILING_HOLD"
    stop_txt = (
        f"当前追踪止盈线 ¥{_fmt_px(pos['trail_stop'], code)}（最高浮盈 +{peak_fav:.2%}，回吐 {trail_drop:.2%} 落袋）"
        if pos.get("trail_stop") is not None
        else f"已进入移动追踪模式（当前守止损 ¥{_fmt_px(pos['active_stop'], code)}，盈利后自动上移）"
    )
    pos["advice_text"] = stop_txt
    pos.setdefault("exit_history", []).append({
        "t": now.strftime("%H:%M:%S"), "event": "MODE_TRAILING",
        "text": stop_txt,
    })
    return True, "ok"


def resume_from_pending_close(
    pos: dict,
    current_price: float | None,
    now: datetime,
    *,
    new_stop: float | None = None,
    is_overnight: bool = False,
) -> tuple[bool, str]:
    """用户选择「我没平 · 继续盯盘」：退出待确认平仓态，并避免下一轮 3 秒立刻死循环重触发。"""
    pc = pos.get("pending_close")
    if not isinstance(pc, dict):
        return False, "当前持仓不在待确认平仓状态"
    code = pos.get("code")
    buy = pos.get("side") == "BUY_T"
    reason = str(pc.get("reason") or "")
    px = float(current_price) if (current_price and float(current_price) > 0) else None
    stop_key = "overnight_stop" if (is_overnight and pos.get("overnight_stop")) else "stop"
    hard_stop = float(pos.get(stop_key) or pos.get("stop") or 0.0)

    pos["pending_close"] = None
    note = ""

    if new_stop is not None and float(new_stop) > 0:
        ns = costs.round_price(float(new_stop), code)
        pos[stop_key] = ns
        if stop_key == "stop":
            pos["stop"] = ns
        pos["breakeven_armed"] = False
        pos["mode"] = "prehang"
        pos["trail_stop"] = None
        pos["active_stop"] = ns
        pos["stage"] = "PREHANG"
        note = f"已恢复盯盘，防守线调整至 ¥{_fmt_px(ns, code)}"
    elif reason in ("保护止盈", "移动止盈"):
        ref_stop = float(pos.get("trail_stop") or pos.get("active_stop") or 0.0)
        still_breached = px is not None and ref_stop > 0 and ((px <= ref_stop) if buy else (px >= ref_stop))
        if still_breached:
            # 仍在保本/追踪线外侧：自动退回预挂限价 + 原硬止损保护，避免 3 秒后立刻再次报警
            pos["breakeven_armed"] = False
            pos["mode"] = "prehang"
            pos["trail_stop"] = None
            if hard_stop > 0 and ((px <= hard_stop) if buy else (px >= hard_stop)):
                widened = costs.round_price(px * (0.995 if buy else 1.005), code)
                pos[stop_key] = widened
                if stop_key == "stop":
                    pos["stop"] = widened
                hard_stop = widened
            pos["active_stop"] = hard_stop
            pos["stage"] = "PREHANG"
            note = f"已恢复预挂盯盘（现价仍低于原保本/追踪线，暂退回硬止损 ¥{_fmt_px(hard_stop, code)} 防守）"
        else:
            pos["stage"] = "TRAILING" if pos.get("mode") == "trailing" else ("PROTECTED" if pos.get("breakeven_armed") else "PREHANG")
            note = f"现价已回到防守线内侧，原样恢复盯盘（防守线 ¥{_fmt_px(pos.get('active_stop'), code)}）"
    else:
        still_breached = px is not None and hard_stop > 0 and ((px <= hard_stop) if buy else (px >= hard_stop))
        if still_breached:
            # 仍在硬止损外侧却决定继续扛：临时顺延 0.5% 防止 3 秒后立刻刷屏，同时提示风险
            widened = costs.round_price(px * (0.995 if buy else 1.005), code)
            pos[stop_key] = widened
            if stop_key == "stop":
                pos["stop"] = widened
            pos["active_stop"] = widened
            pos["stage"] = "PREHANG"
            note = f"已继续盯盘，临时防守线顺延至 ¥{_fmt_px(widened, code)}（请审慎控风险）"
        else:
            pos["active_stop"] = hard_stop
            pos["stage"] = "PREHANG"
            note = f"现价已收回止损线内侧，恢复盯盘（防守线 ¥{_fmt_px(hard_stop, code)}）"

    pos["stage_label"] = STAGE_LABELS.get(pos["stage"], "预挂盯盘")
    pos["advice_code"] = "WAIT_PREHANG"
    pos["advice_text"] = note
    pos.setdefault("exit_history", []).append({
        "t": now.strftime("%H:%M:%S"),
        "event": "RESUME_WATCH",
        "text": note[:120],
    })
    return True, note


def evaluate_position(
    pos: dict,
    price: float,
    quote: dict | None,
    row: dict | None,
    cfg: dict,
    now: datetime,
    *,
    name: str = "",
    is_overnight: bool = False,
    sl_start_hm: int = 940,
    overnight_stop: float | None = None,
) -> dict:
    """每 3 秒评估持仓状态，返回 {close_result, close_title, close_text, close_color, events, changed}。"""
    code = pos.get("code") or ""
    ensure_position_fields(pos, cfg, code=code, now=now)
    buy = pos["side"] == "BUY_T"
    act = "卖出" if buy else "买回"
    fill = float(pos["fill"])
    hang_px = float(pos.get("hang_price") or pos["target"])
    hard_stop = float(overnight_stop if (is_overnight and overnight_stop) else pos["stop"])
    t_hm = now.hour * 100 + now.minute
    qty_txt = fmt_lots_shares(pos.get("shares")) if pos.get("shares") else "今天做T的仓位"
    dynamic_on = bool(cfg.get("dynamic_exit_enabled", True))
    notified: list[str] = pos.setdefault("notified_events", [])
    events: list[dict] = []
    changed = False

    def _emit(key: str, title: str, text: str, color: str = "blue", event_tag: str = "") -> None:
        nonlocal changed
        if key in notified:
            return
        notified.append(key)
        events.append({"key": key, "title": title, "text": text, "color": color})
        pos.setdefault("exit_history", []).append({
            "t": now.strftime("%H:%M:%S"),
            "event": event_tag or key,
            "text": text[:120],
        })
        changed = True

    if price <= 0 or fill <= 0:
        return {"close_result": None, "close_title": "", "close_text": "", "close_color": "", "events": [], "changed": False}

    # 待用户确认已平仓期间（2A）：绝不每 3 秒重复发触发邮件，静默刷新极值；
    # D-036：若此前因保本/止损待确认但用户未平，现价反而重新突破原预挂止盈价，补发一次去重提醒消除盲区
    if isinstance(pos.get("pending_close"), dict):
        fav = _fav_pct(fill, price, buy)
        if fav > float(pos.get("peak_fav_pct") or 0.0):
            pos["peak_fav_pct"] = round(fav, 6)
            pos["peak_price"] = costs.round_price(price, code)
            pos["peak_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            changed = True
        pc_reason = str(pos["pending_close"].get("reason") or "")
        hit_orig_hang = (hang_px > 0) and ((price >= hang_px) if buy else (price <= hang_px))
        if (
            hit_orig_hang
            and pc_reason != "止盈"
            and (pos.get("mode") or "prehang") == "prehang"
            and "PENDING_HIT_TARGET" not in notified
        ):
            tip = (
                f"你此前触发【{pc_reason}】尚未确认平仓，现价 ¥{_fmt_px(price, code)} 已重新突破原预挂止盈价 "
                f"¥{_fmt_px(hang_px, code)}！若券商原限价挂单未撤，可能已止盈成交，请核对券商成交并点「确认已平仓」按实价结账"
            )
            pos["advice_text"] = tip
            _emit(
                "PENDING_HIT_TARGET",
                f"💡 {name} 重破原预挂止盈价 ¥{_fmt_px(hang_px, code)}",
                tip,
                color="red",
                event_tag="PENDING_HIT_TARGET",
            )
        return {"close_result": None, "close_title": "", "close_text": "", "close_color": "", "events": events, "changed": changed}

    # --- 1. 离场触发判定（先查防守/移动止盈，再查预挂限价止盈） ---
    sl_allowed = (not is_overnight) or (t_hm >= int(sl_start_hm))
    mode = pos.get("mode") or "prehang"

    if dynamic_on and mode == "trailing" and pos.get("trail_stop") is not None:
        t_stop = float(pos["trail_stop"])
        hit_trail = (price <= t_stop) if buy else (price >= t_stop)
        if hit_trail and sl_allowed:
            fav_now = _fav_pct(fill, price, buy)
            net_now = fav_now - float(pos.get("cost_pct") or 0.0)
            txt = (
                f"移动止盈触发：最高浮盈 +{float(pos.get('peak_fav_pct') or 0):.2%}（¥{_fmt_px(pos.get('peak_price'), code)}），"
                f"现价 ¥{_fmt_px(price, code)} 回吐触及追踪线 ¥{_fmt_px(t_stop, code)}（净约 {net_now:+.2%}）。"
                f"请按现价{act} {qty_txt} 落袋"
            )
            return {
                "close_result": "移动止盈",
                "close_title": f"🚀 {name} 移动止盈落袋",
                "close_text": txt,
                "close_color": "red",
                "events": events,
                "changed": True,
            }

    if dynamic_on and pos.get("breakeven_armed") and pos.get("active_stop") is not None:
        be_stop = float(pos["active_stop"])
        hit_be = (price <= be_stop) if buy else (price >= be_stop)
        if hit_be and sl_allowed:
            fav_now = _fav_pct(fill, price, buy)
            net_now = fav_now - float(pos.get("cost_pct") or 0.0)
            txt = (
                f"保本止盈触发：曾浮盈 +{float(pos.get('peak_fav_pct') or 0):.2%}（¥{_fmt_px(pos.get('peak_price'), code)}），"
                f"现价 ¥{_fmt_px(price, code)} 回落触及保本防守线 ¥{_fmt_px(be_stop, code)}（净约 {net_now:+.2%}）。"
                f"请撤原挂单 ¥{_fmt_px(hang_px, code)}，按现价{act} {qty_txt} 落袋，绝不让赚单变亏单"
            )
            return {
                "close_result": "保护止盈",
                "close_title": f"🛡️ {name} 保本止盈落袋",
                "close_text": txt,
                "close_color": "red",
                "events": events,
                "changed": True,
            }

    # 预挂限价止盈（prehang 模式或未开动态模式）
    if mode == "prehang" or not dynamic_on:
        hit_tp = (price >= hang_px) if buy else (price <= hang_px)
        if hit_tp:
            prefix = "隔夜接回止盈" if is_overnight else "止盈"
            txt = (
                f"现价 {_fmt_px(price, code)} 到了挂单止盈价 {_fmt_px(hang_px, code)}。"
                f"已预挂限价单的应已 0 滑点成交（系统已自动结单免报备）；没挂的现在{act} {qty_txt}"
            )
            return {
                "close_result": "止盈",
                "close_title": f"✅ {name} {prefix}",
                "close_text": txt,
                "close_color": "red",
                "events": events,
                "changed": True,
            }

    # 初始硬止损（未激活保本时）
    hit_sl = (price <= hard_stop) if buy else (price >= hard_stop)
    if hit_sl and sl_allowed:
        if is_overnight:
            txt = (
                f"隔夜单 #{pos['id']} {sl_start_hm // 100:02d}:{sl_start_hm % 100:02d} 后现价 "
                f"{_fmt_px(price, code)} 触及隔夜宽止损 {_fmt_px(hard_stop, code)}：触发保护止损，请撤原挂单认亏{act} {qty_txt} 还原底仓"
            )
            title = f"⚠️ {name} 隔夜护栏止损"
        else:
            txt = (
                f"现价 {_fmt_px(price, code)} 触及硬止损 {_fmt_px(hard_stop, code)}：判断失误，"
                f"请撤原挂单并认亏{act} {qty_txt}，把仓位还原成底仓"
            )
            title = f"⚠️ {name} 止损"
        return {
            "close_result": "止损",
            "close_title": title,
            "close_text": txt,
            "close_color": "grey",
            "events": events,
            "changed": True,
        }

    if not dynamic_on:
        return {"close_result": None, "close_title": "", "close_text": "", "close_color": "", "events": [], "changed": False}

    # --- 2. 更新持仓极值（最高浮盈） ---
    fav = _fav_pct(fill, price, buy)
    old_peak_fav = float(pos.get("peak_fav_pct") or 0.0)
    if fav > old_peak_fav:
        pos["peak_fav_pct"] = round(fav, 6)
        pos["peak_price"] = costs.round_price(price, code)
        pos["peak_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        changed = True
    peak_fav = float(pos.get("peak_fav_pct") or 0.0)
    base_tp = float(pos.get("base_tp") or abs(hang_px / fill - 1.0) or 0.011)
    hang_fav = max(0.001, _fav_pct(fill, hang_px, buy))
    be_pct = float(pos.get("breakeven_pct") or 0.0025)
    be_px = float(pos.get("breakeven_price") or _price_from_fav(fill, be_pct, buy, code))
    arm_pct = float(pos.get("arm_pct") or _arm_pct_for(pos["side"], base_tp, cfg))
    trail_drop = float(pos.get("trail_drop") or 0.0030)
    bid_ratio, bid1, ask1 = _book_bid_ratio(quote)

    # --- 3. 情景 A：浮盈越过保护线 → 锁定保本止损上移 ---
    if peak_fav >= arm_pct and not pos.get("breakeven_armed"):
        pos["breakeven_armed"] = True
        pos["active_stop"] = be_px
        if mode == "prehang":
            pos["stage"] = "PROTECTED"
            pos["stage_label"] = STAGE_LABELS["PROTECTED"]
            pos["advice_code"] = "PROTECT_ARMED"
            pos["advice_text"] = (
                f"已锁定保本防守位 ¥{_fmt_px(be_px, code)}（覆盖 {float(pos['cost_pct']):.2%} 真实费率）；"
                f"继续等预挂 ¥{_fmt_px(hang_px, code)} 成交，跌破 ¥{_fmt_px(be_px, code)} 立刻保本落袋"
            )
        _emit(
            "PROTECT_ARMED",
            f"🛡️ {name} 已锁保本位 ¥{_fmt_px(be_px, code)}",
            f"浮盈已达 +{peak_fav:.2%}（¥{_fmt_px(pos['peak_price'], code)}），防守线已从 "
            f"¥{_fmt_px(hard_stop, code)} 上移至保本微盈位 ¥{_fmt_px(be_px, code)}。"
            f"继续持有等预挂 ¥{_fmt_px(hang_px, code)} 成交；若回落破位系统将提醒撤单落袋",
            color="blue",
            event_tag="PROTECT_ARMED",
        )

    # --- 4. 移动止盈模式：单调抬高追踪止盈线 ---
    if mode == "trailing":
        if peak_fav >= be_pct:
            pos["breakeven_armed"] = True
            floor_pct = max(be_pct, base_tp - 0.0010) if peak_fav >= base_tp else be_pct
            cand_pct = max(floor_pct, peak_fav - trail_drop)
            cand_px = _price_from_fav(fill, cand_pct, buy, code)
            prev_ts = pos.get("trail_stop")
            if prev_ts is None or (buy and cand_px > float(prev_ts)) or ((not buy) and cand_px < float(prev_ts)):
                pos["trail_stop"] = cand_px
                pos["active_stop"] = cand_px
                changed = True
            pos["stage"] = "TRAILING"
            pos["stage_label"] = STAGE_LABELS["TRAILING"]
            pos["advice_code"] = "TRAILING_HOLD"
            pos["advice_text"] = (
                f"移动止盈追踪中：最高 +{peak_fav:.2%}（¥{_fmt_px(pos['peak_price'], code)}），"
                f"当前止盈线 ¥{_fmt_px(pos['trail_stop'], code)}（回吐 {trail_drop:.2%} 自动提醒落袋）"
            )
        return {"close_result": None, "close_title": "", "close_text": "", "close_color": "", "events": events, "changed": changed}

    # --- 5. 情景 C：逼近预挂价且脉冲极强 → 提醒可撤单转移动止盈追踪 ---
    strong_near = float(cfg.get("exit_strong_near_pct", 0.0020))
    if (
        (hang_fav - fav) <= strong_near
        and fav >= arm_pct
        and _is_strong_impulse(buy, row, bid_ratio)
        and "OFFER_TRAIL" not in notified
    ):
        pos["stage"] = "STRONG_TRAIL_OFFER"
        pos["stage_label"] = STAGE_LABELS["STRONG_TRAIL_OFFER"]
        pos["advice_code"] = "OFFER_TRAIL"
        pos["advice_text"] = (
            f"强脉冲逼近挂单价 ¥{_fmt_px(hang_px, code)}（现价 ¥{_fmt_px(price, code)}）："
            f"若想吃大波段，可撤原挂单并点「转移动追踪」（回吐 {trail_drop:.2%} 再出）；不撤则原单自动成交"
        )
        _emit(
            "OFFER_TRAIL",
            f"🚀 {name} 脉冲强劲，可撤挂单转追踪",
            pos["advice_text"],
            color="orange",
            event_tag="OFFER_TRAIL",
        )
        return {"close_result": None, "close_title": "", "close_text": "", "close_color": "", "events": events, "changed": changed}

    # --- 6. 情景 B：冲高受阻（距挂价差几分钱、停滞达标且动能转弱）→ 建议贴高点微调改挂 ---
    stall_ratio = float(cfg.get("exit_stall_tp_ratio", 0.75))
    stall_mins = (
        float(cfg.get("exit_stall_minutes_buy", cfg.get("exit_stall_minutes", 5.0)))
        if buy
        else float(cfg.get("exit_stall_minutes_sell", cfg.get("exit_stall_minutes", 3.0)))
    )
    peak_dt = _parse_ts(pos.get("peak_at"))
    stalled_sec = (now - peak_dt).total_seconds() if peak_dt else 0.0
    if (
        peak_fav >= hang_fav * stall_ratio
        and fav >= be_pct
        and stalled_sec >= stall_mins * 60.0
        and _is_stalling_fading(buy, row, bid_ratio, fav, peak_fav)
        and "AMEND_NEAR_HIGH" not in notified
    ):
        # D-036 收窄改挂让幅：贴近高点回吐 <=0.15% 与盘口价取较优者，避免一次性贱卖，同时严格优于保本线+0.15%
        raw_sug = (bid1 if (buy and bid1 and bid1 > 0) else (ask1 if ((not buy) and ask1 and ask1 > 0) else price))
        raw_sug_r = costs.round_price(raw_sug, code)
        peak_tight = _price_from_fav(fill, max(be_pct + 0.0015, peak_fav - 0.0015), buy, code)
        floor_px = _price_from_fav(fill, be_pct + 0.0015, buy, code)
        tick = 10 ** (-costs.tick_decimals(code))
        if buy:
            sug_px = min(costs.round_price(hang_px - tick, code), max(raw_sug_r, peak_tight, floor_px, be_px))
            valid_amend = sug_px < hang_px and sug_px >= be_px
        else:
            sug_px = max(costs.round_price(hang_px + tick, code), min(raw_sug_r, peak_tight, floor_px, be_px))
            valid_amend = sug_px > hang_px and sug_px <= be_px
        if valid_amend:
            gap_yuan = abs(hang_px - float(pos["peak_price"]))
            pos["suggested_hang"] = sug_px
            pos["stage"] = "STALL_AMEND"
            pos["stage_label"] = STAGE_LABELS["STALL_AMEND"]
            pos["advice_code"] = "AMEND_NEAR_HIGH"
            pos["advice_text"] = (
                f"冲高受阻（最高 ¥{_fmt_px(pos['peak_price'], code)} 距挂价差 ¥{_fmt_px(gap_yuan, code)}，停滞 {stalled_sec / 60:.0f} 分钟且动能转弱）："
                f"建议撤原挂单 ¥{_fmt_px(hang_px, code)}，微调改挂 ¥{_fmt_px(sug_px, code)} 主动落袋"
            )
            _emit(
                "AMEND_NEAR_HIGH",
                f"⚡ {name} 冲高受阻，建议改挂 ¥{_fmt_px(sug_px, code)}",
                pos["advice_text"],
                color="orange",
                event_tag="AMEND_NEAR_HIGH",
            )
            return {"close_result": None, "close_title": "", "close_text": "", "close_color": "", "events": events, "changed": changed}

    # --- 7. 情景 D：弱势久盘 + 板块转差 → 建议把高目标预挂降级至保本微盈位 ---
    weak_mins = float(cfg.get("exit_weak_hold_minutes", 45.0))
    fill_dt = _parse_ts(pos.get("fill_at"))
    held_sec = (now - fill_dt).total_seconds() if fill_dt else 0.0
    if (
        (not pos.get("breakeven_armed"))
        and peak_fav < arm_pct
        and fav < 0.0
        and held_sec >= weak_mins * 60.0
        and _is_weak_deteriorating(buy, price, row)
        and "DEGRADE_WEAK" not in notified
    ):
        vwap = float(row.get("vwap")) if (isinstance(row, dict) and row.get("vwap")) else None
        sug_px = be_px
        if vwap and vwap > 0:
            vwap_r = costs.round_price(vwap, code)
            if buy and vwap_r > be_px and vwap_r < hang_px:
                sug_px = min(vwap_r, costs.round_price((be_px + vwap_r) / 2.0, code))
            elif (not buy) and vwap_r < be_px and vwap_r > hang_px:
                sug_px = max(vwap_r, costs.round_price((be_px + vwap_r) / 2.0, code))
        pos["suggested_hang"] = sug_px
        pos["stage"] = "WEAK_DEGRADE"
        pos["stage_label"] = STAGE_LABELS["WEAK_DEGRADE"]
        pos["advice_code"] = "DEGRADE_WEAK"
        pos["advice_text"] = (
            f"持仓已 {held_sec / 60:.0f} 分钟偏弱且板块/均线受压：建议将预挂单从 "
            f"¥{_fmt_px(hang_px, code)} 下调至保本微盈位 ¥{_fmt_px(sug_px, code)}，遇反抽优先平推离场"
        )
        _emit(
            "DEGRADE_WEAK",
            f"📉 {name} 偏弱久盘，建议降级挂单 ¥{_fmt_px(sug_px, code)}",
            pos["advice_text"],
            color="orange",
            event_tag="DEGRADE_WEAK",
        )

    return {"close_result": None, "close_title": "", "close_text": "", "close_color": "", "events": events, "changed": changed}
