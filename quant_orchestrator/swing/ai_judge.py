"""V2.2 AI 慢思考复核裁判（P1：正则提取6位代码防 002467.SZ 截错 + 新闻带时间戳 + 补齐均线/形态/目标区）。"""
from __future__ import annotations

import json
import re
from typing import Any

from ..log import get_logger
from ..watch import llm
from . import strategies

logger = get_logger(__name__)

_CODE6_RE = re.compile(r"(\d{6})")

_PREMARKET_SYSTEM = """你是「QUANT·SWING V2」A股主板短线波段选股裁判（基于52天实盘蒸馏与全A3177股IS/OOS统计校准）。
你的任务是对量化初筛通过的主板候选股做盘前慢思考复核，严守以下铁律：
1. 硬排雷优先：若近期新闻（注意时间戳，区分旧澄清与新雷）含立案/造假/业绩预亏/大额减持/监管警示/退市风险，直接 verdict="REJECT"、score<=25。
2. 市场周期适配：
   - ICE_PANIC（单日恐慌错杀窗）：核心高辨识度股次日深水错杀与非一字反核胜率显著高于常规日，优质核心可给高分；
   - PASS/REDUCE（常规或偏弱）：提高主线辨识度与筹码轻度要求，剔除杂毛跟风；
   - FREEZE（连续熊市熔断）：除防御跷跷板(is_defensive=true)外一律谨慎(WATCH/REJECT)。
3. 压异动反核(B_anti_nuke)：核对 dev_10d_prev（对指数10日偏离）是否贴近监管红线、量比是否缩量且非一字死封；若高换手派发或非真核心则降级。
4. 结合均线结构(ma5/ma10/ma20)、高位对子顶(is_double_top)、筹码套牢与目标买点区间综合评估，禁止臆测静态五档委比。
5. 严格只输出纯 JSON，不得输出任何 markdown 围栏以外的多余解释。
输出格式：
{"reviews":[{"code":"002467","score":82,"verdict":"PASS","reason":"一句精准操盘逻辑(<=55字)","risks":["主要风险点1","风险点2"]}]}
verdict 只能为 "PASS"（score>=65）、"WATCH"（50~64）、"REJECT"（<50）。"""

_INTRADAY_SYSTEM = """你是「QUANT·SWING V2」盘中实时二次风控复核员。
确定性硬规则已经检测到预案股触发深水/反核买点，请结合实时价格、VWAP、主动买占比、封单递减速率与板块锚点共振，做 1 秒级快速风控复核。
严格只输出纯 JSON：
{"action":"GO","score":78,"note":"一句话操盘提示(<=45字)"}
action 只能为 "GO"（允许执行）、"WAIT"（再等企稳或锚点确认）、"ABORT"（明显异常放弃）。"""


def _extract_code6(raw: Any) -> str:
    m = _CODE6_RE.search(str(raw or ""))
    return m.group(1) if m else ""


def _extract_json(text: str) -> dict | None:
    s = str(text or "").strip()
    if not s:
        return None
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S).strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, flags=re.S)
    if m:
        s = m.group(1)
    else:
        i, j = s.find("{"), s.rfind("}")
        if i >= 0 and j > i:
            s = s[i:j + 1]
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _chat_json(cfg: dict, system: str, user_payload: str, model_key: str, timeout: float) -> tuple[dict | None, str]:
    if not cfg.get("ai_enabled", True):
        return None, "AI已关闭"
    ok, err = llm.available(cfg)
    if not ok:
        return None, err

    models = [str(cfg.get(model_key) or "").strip()]
    fb = str(cfg.get("ai_fallback_model") or "").strip()
    if fb and fb not in models:
        models.append(fb)
    models = [m for m in models if m]
    if not models:
        return None, "未配置模型"

    last_err = ""
    for mid in models:
        try:
            cli = llm.client(cfg, timeout=timeout)
            resp = cli.chat.completions.create(
                model=mid,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_payload},
                ],
                temperature=0.2,
                max_tokens=int(cfg.get("ai_max_tokens", 1800)),
            )
            txt = (resp.choices[0].message.content or "") if resp.choices else ""
            parsed = _extract_json(txt)
            if parsed is not None:
                return parsed, f"ok:{mid}"
            last_err = f"{mid}返回非JSON"
        except Exception as exc:
            last_err = f"{mid}:{type(exc).__name__}:{str(exc)[:60]}"
            logger.warning("SWING AI 调用失败(%s): %s", mid, last_err)
    return None, last_err or "AI调用失败"


def review_candidates(
    regime: dict[str, Any],
    candidates: list[dict[str, Any]],
    cfg: dict,
) -> tuple[list[dict[str, Any]], str]:
    """对前 N 只量化候选股执行批量盘前慢思考 AI 复核。"""
    if not candidates:
        return [], "无候选标的"

    max_n = max(1, int(cfg.get("ai_max_candidates_review", 10)))
    top = candidates[:max_n]
    compact_cands = []
    for it in top:
        compact_cands.append({
            "code": it["code"],
            "name": it["name"],
            "sector": it.get("sector", ""),
            "strategy": it["strategy"],
            "strategy_label": strategies.STRATEGY_LABELS.get(it["strategy"], it["strategy"]),
            "quant_score": it.get("quant_score", 0),
            "score_notes": it.get("score_notes") or [],
            "circ_mv_yi": it.get("circ_mv_yi"),
            "prev_close": it.get("prev_close"),
            "prev_chg_pct": it.get("prev_chg"),
            "lu_10d": it.get("lu_10d"),
            "lu_20d": it.get("lu_20d"),
            "vol_ratio": it.get("vol_ratio"),
            "dev_10d_pct": it.get("dev_10d"),
            "dev_10d_prev_pct": it.get("dev_10d_prev"),
            "base_roll_next_chg_pct": it.get("base_roll_next_10d_chg"),
            "overhead_pct": it.get("overhead_pct"),
            "ma5": it.get("ma5"),
            "ma10": it.get("ma10"),
            "ma20": it.get("ma20"),
            "is_double_top": bool(it.get("is_double_top")),
            "target_zone": it.get("target_zone", ""),
            "is_defensive": bool(it.get("is_defensive")),
            "anchors": [f"{a.get('code')}{a.get('name', '')}" for a in (it.get("anchors") or [])],
            "quant_rationale": it.get("quant_rationale", ""),
            "news": [f"[{n.get('time', '')}] {n.get('title', '')}" for n in (it.get("news") or [])[:4]],
        })

    payload = json.dumps({
        "date": regime.get("date", ""),
        "regime": {
            "state": regime.get("state", "PASS"),
            "down_ratio_pct": regime.get("down_ratio"),
            "lu_cnt": regime.get("lu_cnt"),
            "ld_cnt": regime.get("ld_cnt"),
            "plu_avg_pct": regime.get("plu_avg"),
            "sz_above_ma20": regime.get("sz_above_ma20"),
            "fading_sectors": regime.get("fading_sectors") or [],
            "hot_sectors": [x.get("sector") for x in (regime.get("hot_sectors") or [])[:5]],
            "summary": regime.get("summary", ""),
        },
        "candidates": compact_cands,
    }, ensure_ascii=False)

    parsed, status = _chat_json(
        cfg,
        _PREMARKET_SYSTEM,
        payload,
        model_key="ai_scanner_model",
        timeout=float(cfg.get("ai_timeout_sec", 25.0)),
    )
    if not parsed or not isinstance(parsed.get("reviews"), list):
        for it in candidates:
            it.setdefault("ai_score", -1)
            it.setdefault("ai_verdict", "PENDING")
            if not it.get("ai_reason"):
                it["ai_reason"] = f"AI复核降级({status})，暂按量化弹性评分排序"
        return candidates, f"fallback:{status}"

    min_ai = float(cfg.get("ai_min_score", 65))
    by_code: dict[str, dict] = {}
    for rv in parsed["reviews"]:
        if isinstance(rv, dict) and rv.get("code"):
            c6 = _extract_code6(rv["code"])
            if c6:
                by_code[c6] = rv

    for it in candidates:
        rv = by_code.get(it["code"])
        if rv:
            try:
                sc = max(0.0, min(100.0, float(rv.get("score", 60))))
            except (TypeError, ValueError):
                sc = 60.0
            vd = str(rv.get("verdict") or "").upper()
            if vd not in ("PASS", "WATCH", "REJECT"):
                vd = "PASS" if sc >= min_ai else ("WATCH" if sc >= 50 else "REJECT")
            it["ai_score"] = round(sc, 1)
            it["ai_verdict"] = vd
            it["ai_reason"] = str(rv.get("reason") or "")[:120]
            risks = rv.get("risks")
            it["ai_risks"] = [str(x)[:60] for x in risks[:4]] if isinstance(risks, list) else []
        else:
            it.setdefault("ai_score", -1)
            it.setdefault("ai_verdict", "PENDING")
            it.setdefault("ai_reason", "超出Top复核配额，按量化初筛保留观察")
            it.setdefault("ai_risks", [])
    return candidates, status


def review_intraday_signal(
    sig: dict[str, Any],
    item: dict[str, Any],
    regime: dict[str, Any] | None,
    cfg: dict,
) -> dict[str, Any]:
    """盘中确定性规则触发后的轻量二次复核（硬超时 8 秒，失败绝不阻塞买点）。"""
    payload = json.dumps({
        "time": sig.get("time"),
        "regime": (regime or {}).get("state", "PASS"),
        "code": sig.get("code"),
        "name": sig.get("name"),
        "sector": sig.get("sector"),
        "strategy": sig.get("strategy"),
        "trigger_px": sig.get("trigger_px"),
        "trigger_chg_pct": sig.get("trigger_chg"),
        "vwap": sig.get("vwap"),
        "active_buy_ratio": sig.get("active_buy_ratio"),
        "seal_decay_rate": sig.get("seal_decay_rate"),
        "anchor_status": sig.get("anchor_status"),
        "trigger_reason": sig.get("trigger_reason"),
        "premarket_plan": {
            "quant_score": item.get("quant_score"),
            "ai_score": item.get("ai_score"),
            "ai_reason": item.get("ai_reason"),
            "target_zone": item.get("target_zone"),
        },
    }, ensure_ascii=False)

    parsed, status = _chat_json(
        cfg,
        _INTRADAY_SYSTEM,
        payload,
        model_key="ai_intraday_model",
        timeout=min(10.0, float(cfg.get("ai_timeout_sec", 25.0))),
    )
    if not parsed:
        return {"action": "GO_QUANT", "score": -1.0, "note": f"AI快核跳过({status})，按确定性微结构规则放行"}
    act = str(parsed.get("action") or "GO").upper()
    if act not in ("GO", "WAIT", "ABORT"):
        act = "GO"
    try:
        sc = max(0.0, min(100.0, float(parsed.get("score", 70))))
    except (TypeError, ValueError):
        sc = 70.0
    return {
        "action": act,
        "score": round(sc, 1),
        "note": str(parsed.get("note") or "")[:100],
    }
