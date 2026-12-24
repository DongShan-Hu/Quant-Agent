"""V2.2 四态市场周期与情绪门禁（PASS / REDUCE / ICE_PANIC / FREEZE）+ Fail-Closed 保护。

V2.2 审计修补：
  - P0-6 Fail-Closed：全主板有效样本不足（或行情拉取失败）时强制返回 FREEZE + data_ok=False，绝不默认 PASS；
  - P1 对齐：fading_sectors 阈值统一读取 params.fading_min_stocks（默认 2，与 backtest.py 一致）；
  - P2：涨跌停判定优先用快照涨跌停价，缺失时按精确主板分位公式；lu_codes_today 不再截断 120 只。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from . import market_data, settings


def evaluate_market_regime(
    all_spots: dict[str, dict],
    cfg: dict,
    indices: dict[str, dict] | None = None,
    bank_chg: float | None = None,
    severe_dev_by_sector: dict[str, list[str]] | None = None,
    trade_date: str | None = None,
    prev_lu_codes: list[str] | None = None,
    bench_flags: dict[str, Any] | None = None,
    prev_consec_bear: int = 0,
    prev_consec_panic: int = 0,
    min_valid_samples: int = 50,
) -> dict[str, Any]:
    """根据全 A 主板实时/收盘快照 + 基准指数趋势计算当日 V2.2 四态周期门禁。"""
    p = cfg.get("params") or {}
    sector_map = settings.load_sector_map()
    if indices is None or bank_chg is None:
        idx_res, b_res = market_data.fetch_indices_and_banks()
        indices = indices if indices is not None else idx_res
        bank_chg = bank_chg if bank_chg is not None else b_res

    up_cnt = 0
    down_cnt = 0
    flat_cnt = 0
    lu_cnt = 0
    ld_cnt = 0
    mb_amt_yi = 0.0
    below_avg_cnt = 0
    lu_codes_today: list[str] = []
    sec_chgs: dict[str, list[float]] = defaultdict(list)
    sec_lu: Counter = Counter()

    prev_lu_set = set(settings.clean_code(c) for c in (prev_lu_codes or []))
    plu_chgs: list[float] = []

    for code, s in (all_spots or {}).items():
        if not settings.is_main_board(code):
            continue
        px = float(s.get("最新价") or 0)
        prev = float(s.get("昨收") or 0)
        if px <= 0 or prev <= 0:
            continue
        if "ST" in str(s.get("名称") or "").upper():
            continue
        chg = px / prev - 1.0
        if chg > 0.0001:
            up_cnt += 1
        elif chg < -0.0001:
            down_cnt += 1
        else:
            flat_cnt += 1

        if code in prev_lu_set:
            plu_chgs.append(chg * 100.0)

        lu_px = float(s.get("涨停价") or 0)
        ld_px = float(s.get("跌停价") or 0)
        is_lu = (lu_px > 0 and px >= lu_px - 0.005) or (lu_px <= 0 and chg >= 0.0985)
        is_ld = (ld_px > 0 and px <= ld_px + 0.005) or (ld_px <= 0 and chg <= -0.0985)
        if is_lu:
            lu_cnt += 1
            lu_codes_today.append(code)
        if is_ld:
            ld_cnt += 1

        amt_yi = float(s.get("成交额_万") or 0) / 10000.0
        mb_amt_yi += amt_yi
        vwap_est = float(s.get("vwap_est") or 0)
        if vwap_est > 0 and px < vwap_est * 0.998:
            below_avg_cnt += 1

        sec = sector_map.get(code)
        if sec:
            sec_chgs[sec].append(chg * 100.0)
            if is_lu:
                sec_lu[sec] += 1

    valid_total = up_cnt + down_cnt + flat_cnt
    dt_str = trade_date or ""
    if not dt_str:
        for s in (all_spots or {}).values():
            t = str(s.get("时间") or "")
            if len(t) >= 8 and t[:8].isdigit():
                dt_str = f"{t[:4]}-{t[4:6]}-{t[6:8]}"
                break
    if not dt_str:
        dt_str = datetime.now().strftime("%Y-%m-%d")

    sh_chg = float((indices.get("sh000001") or {}).get("chg") or 0.0)
    cyb_chg = float((indices.get("sz399006") or {}).get("chg") or 0.0)

    # P0-6 Fail-Closed：全主板有效样本严重缺失时绝不放行 PASS
    if valid_total < min_valid_samples:
        reason = f"行情数据异常(有效主板样本仅{valid_total}<{min_valid_samples})，Fail-Closed强制熔断禁止新开仓"
        return {
            "date": dt_str, "data_ok": False, "state": "FREEZE",
            "up_cnt": up_cnt, "down_cnt": down_cnt, "flat_cnt": flat_cnt,
            "down_ratio": 0.0, "below_vwap_ratio": 0.0, "lu_cnt": lu_cnt, "ld_cnt": ld_cnt,
            "est_amt_yi": 0.0, "bank_chg": float(bank_chg or 0.0), "sh_chg": sh_chg, "cyb_chg": cyb_chg,
            "plu_avg": 0.0, "sz_above_ma20": False, "sh_above_ma20": False,
            "consec_bear": prev_consec_bear, "consec_panic": prev_consec_panic,
            "lu_codes_today": [], "indices": indices, "hot_sectors": [], "weak_sectors": [],
            "fading_sectors": [], "rot_sectors": [], "reasons": [reason], "summary": reason,
        }

    total = max(1, valid_total)
    down_ratio = down_cnt / total
    below_vwap_ratio = below_avg_cnt / total
    est_all_amt_yi = round(mb_amt_yi / 0.65, 1)
    plu_avg = round(sum(plu_chgs) / len(plu_chgs), 2) if plu_chgs else 0.0

    # P0-6：基准指数日线缺失时 Fail-Closed 视为 False（进入保守 REDUCE，不盲目乐观）
    bflags = bench_flags or {}
    bench_ok = bool(bflags.get("bench_ok", True))
    sz_above = bool(bflags.get("sz_above_ma20", False)) if bench_ok else False
    sz_slope = float(bflags.get("sz_ma20_slope", 0.0))
    sh_above = bool(bflags.get("sh_above_ma20", False)) if bench_ok else False

    sec_rank = []
    for sec, arr in sec_chgs.items():
        if len(arr) >= 5:
            sec_rank.append({
                "sector": sec,
                "avg_chg": round(sum(arr) / len(arr), 2),
                "lu_cnt": int(sec_lu[sec]),
                "count": len(arr),
            })
    sec_rank.sort(key=lambda x: (x["lu_cnt"], x["avg_chg"]), reverse=True)
    hot_sectors = sec_rank[:6]
    weak_sectors = sorted(sec_rank, key=lambda x: x["avg_chg"])[:4]

    freeze_consec_bear = int(p.get("freeze_consec_bear_days", 2))
    freeze_ld_cnt = int(p.get("freeze_ld_count", 30))
    ice_down = float(p.get("ice_down_ratio", 0.72))
    ice_ld = int(p.get("ice_ld_count", 15))

    is_bear_day = bench_ok and (not sz_above) and (sz_slope < 0) and (plu_avg < -0.5 or ld_cnt >= 20 or down_ratio >= ice_down)
    consec_bear = (prev_consec_bear + 1) if is_bear_day else 0
    is_panic_day = (down_ratio >= ice_down and ld_cnt >= ice_ld) or (bool(plu_chgs) and plu_avg <= -1.0 and ld_cnt >= 12)
    consec_panic = (prev_consec_panic + 1) if is_panic_day else 0

    reasons: list[str] = []
    if (
        consec_bear >= freeze_consec_bear
        or (ld_cnt >= freeze_ld_cnt and lu_cnt <= ld_cnt)
        or consec_panic >= 3
        or (down_ratio >= 0.78 and lu_cnt <= max(ld_cnt, 12))
    ):
        state = "FREEZE"
        reasons.append(
            f"空仓熔断(FREEZE)：主板跌{down_ratio*100:.1f}% / 涨停{lu_cnt}:跌停{ld_cnt}"
            + (f" / 连续主跌{consec_bear}天" if consec_bear >= freeze_consec_bear else "")
            + (f" / 昨涨停均{plu_avg:+.2f}%" if plu_chgs else "")
            + "，禁开多头进攻仓，仅观察防御跷跷板"
        )
    elif is_panic_day:
        state = "ICE_PANIC"
        reasons.append(
            f"冰点错杀修复窗(ICE_PANIC)：主板跌{down_ratio*100:.1f}% / 跌停{ld_cnt}家"
            + (f" / 昨涨停均{plu_avg:+.2f}%" if plu_chgs else "")
            + "，非连续崩盘，次日核心深水错杀低吸与缩量反核历史期望显著占优"
        )
    elif (
        (not bench_ok)
        or (not sz_above)
        or down_ratio >= 0.65
        or (ld_cnt >= 20 and lu_cnt < ld_cnt * 1.5)
        or (below_vwap_ratio >= 0.80 and sh_chg < -0.5)
        or (float(bank_chg or 0.0) >= 1.2 and cyb_chg <= -1.2)
    ):
        state = "REDUCE"
        if not bench_ok:
            reasons.append("基准指数日线获取缺失，Fail-Closed 保守降级为 REDUCE")
        elif not sz_above:
            reasons.append("深证A指位于MA20下方，趋势偏弱降仓精选")
        if float(bank_chg or 0.0) >= 1.2 and cyb_chg <= -1.2:
            reasons.append(f"银行护盘抽血({bank_chg:+.2f}%)、创业板弱势({cyb_chg:+.2f}%)，忌追高")
        if down_ratio >= 0.65 or ld_cnt >= 20:
            reasons.append(f"分化偏弱(下跌{down_ratio*100:.1f}%, 跌停{ld_cnt}家)，暂停多头进攻仅看防御")
        if not reasons:
            reasons.append(f"{below_vwap_ratio*100:.0f}%个股在均价下方，场内抛压重")
    else:
        state = "PASS"
        reasons.append(
            f"正常活跃期(PASS)：上涨{up_cnt}/下跌{down_cnt}，涨停{lu_cnt}/跌停{ld_cnt}"
            + (f"，昨涨停均{plu_avg:+.2f}%" if plu_chgs else "")
            + "，严格只做预案深水与缩量核心，禁止浅水追高"
        )

    fading_min = int(p.get("fading_min_stocks", 2))
    fading_sectors = sorted([s for s, lst in (severe_dev_by_sector or {}).items() if len(lst) >= fading_min])
    rot_sectors: list[str] = []
    if hot_sectors:
        top_names = "、".join(f"{x['sector']}({x['lu_cnt']}板/{x['avg_chg']:+.1f}%)" for x in hot_sectors[:3])
        rot_sectors.append(f"当日领涨主线：{top_names}")
    if fading_sectors:
        reasons.append(f"异动退潮预警：{'/'.join(fading_sectors[:3])} 存在>={fading_min}只10日基准偏离>=85%高标，次日防兑现")
        rot_sectors.append("高位异动退潮后关注低位承接跷跷板（机械/机器人、低位AI应用、消费）")
    if state in ("REDUCE", "FREEZE", "ICE_PANIC"):
        rot_sectors.append("防御跷跷板：白酒/黄金抗跌走强可轻仓潜伏，但全场一致避险冲高(+7.5%)即反向兑现")

    return {
        "date": dt_str,
        "data_ok": True,
        "state": state,
        "up_cnt": up_cnt,
        "down_cnt": down_cnt,
        "flat_cnt": flat_cnt,
        "down_ratio": round(down_ratio * 100.0, 1),
        "below_vwap_ratio": round(below_vwap_ratio * 100.0, 1),
        "lu_cnt": lu_cnt,
        "ld_cnt": ld_cnt,
        "est_amt_yi": est_all_amt_yi,
        "bank_chg": float(bank_chg or 0.0),
        "sh_chg": sh_chg,
        "cyb_chg": cyb_chg,
        "plu_avg": plu_avg,
        "sz_above_ma20": sz_above,
        "sh_above_ma20": sh_above,
        "consec_bear": consec_bear,
        "consec_panic": consec_panic,
        "lu_codes_today": lu_codes_today,
        "indices": indices,
        "hot_sectors": hot_sectors,
        "weak_sectors": weak_sectors,
        "fading_sectors": fading_sectors,
        "rot_sectors": rot_sectors,
        "reasons": reasons,
        "summary": "；".join(reasons),
    }
