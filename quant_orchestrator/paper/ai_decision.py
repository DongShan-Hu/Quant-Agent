"""AI quick decision layer — 每次显著波动由 LLM 实时裁决该不该操作。

不是完整的多智能体辩论（太慢太贵），而是一次精简的 DeepSeek 调用：
把实时量价数据、持仓、盘口、分钟走势、大盘状态打包喂给模型，
3~10 秒返回 buy/sell/hold + 理由。每次 ~¥0.05。

设计原则：
  - 规则引擎做 5 秒轮询，只有显著事件才触发本模块
  - 冷却机制防止同一标的反复调 LLM（默认 10 分钟）
  - AI 说 hold 就不动，说 buy/sell 才执行
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

# 冷却记录: {symbol: last_ask_timestamp}
_cooldown: dict[str, float] = {}
COOLDOWN_SECONDS = int(os.getenv("QO_AI_COOLDOWN", "600"))  # 默认10分钟


@dataclass
class AIDecision:
    action: str        # "buy_t" / "sell_t" / "hold"
    reason: str        # AI 给出的理由
    confidence: str    # "high" / "medium" / "low"
    raw: str           # 原始回复


def in_cooldown(symbol: str) -> bool:
    last = _cooldown.get(symbol, 0)
    return (time.time() - last) < COOLDOWN_SECONDS


def mark_asked(symbol: str) -> None:
    _cooldown[symbol] = time.time()


def quick_decide(
    symbol: str,
    name: str,
    spot: dict,
    vwap: float | None,
    minute_trend: str,
    position: dict | None,
    market_regime: str,
    t_today: int,
    trigger_event: str,
) -> AIDecision:
    """Ask DeepSeek for a quick intraday T-trading decision.

    Args:
        symbol: stock code
        name: stock name
        spot: tencent realtime snapshot dict
        vwap: today's VWAP
        minute_trend: recent 5-min price trajectory description
        position: current holding dict or None
        market_regime: e.g. "震荡市"
        t_today: number of completed T trades today
        trigger_event: what triggered this decision (e.g. "VWAP偏离+1.3%")

    Returns AIDecision with action/reason/confidence.
    """
    from openai import OpenAI

    price = spot.get("最新价", 0)
    dev_pct = (price / vwap - 1) * 100 if vwap else 0
    pos_info = "空仓" if not position else f"持仓{position['shares']}股 @ 成本{position['avg_cost']:.2f}"

    prompt = f"""你是量化交易AI，基于以下A股实时数据判断盘中做T操作。只回复一行，格式: ACTION|CONFIDENCE|REASON

ACTION选项:
- SELL_T: 卖出一部分底仓做正T（高价卖出，等回落买回）
- BUY_T: 买入做反T（低价买入，等反弹卖出）
- HOLD: 不动，等待更好机会

CONFIDENCE: HIGH/MEDIUM/LOW
REASON: 一句话中文理由（不超过50字）

---
股票: {name}({symbol})
当前持仓: {pos_info}
触发事件: {trigger_event}

实时数据:
  最新价: {price} (昨收{spot.get('昨收', '-')})
  VWAP: {vwap:.2f} (偏离{dev_pct:+.2f}%)
  量比: {spot.get('量比', '-')} | 换手率: {spot.get('换手率', '-')}%
  外盘/内盘: {spot.get('外盘_手', 0):.0f}/{spot.get('内盘_手', 0):.0f}
  五档: 买一{spot.get('五档', {}).get('买', [('-','-')])[0]} 卖一{spot.get('五档', {}).get('卖', [('-','-')])[0]}
  PE_TTM: {spot.get('PE_TTM', '-')} | 振幅: {spot.get('振幅', '-')}%
  涨停价: {spot.get('涨停价', '-')} | 跌停价: {spot.get('跌停价', '-')}
  近5分钟走势: {minute_trend}

大盘状态: {market_regime}
今日已做T: {t_today}次
---

请判断: 当前是否应该操作？"""

    api_key = os.getenv("DEEPSEEK_API_KEY", "")
    if not api_key:
        return AIDecision("hold", "未配置 DEEPSEEK_API_KEY", "low", "")

    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com/v1")

    try:
        resp = client.chat.completions.create(
            model=os.getenv("QO_AI_T_MODEL", "deepseek-chat"),
            messages=[{"role": "user", "content": prompt}],
            max_tokens=120,
            temperature=0.3,
        )
        raw = resp.choices[0].message.content.strip()
        mark_asked(symbol)
    except Exception as exc:
        return AIDecision("hold", f"LLM调用失败: {type(exc).__name__}", "low", "")

    # Parse: ACTION|CONFIDENCE|REASON
    parts = raw.split("|")
    if len(parts) >= 3:
        action_raw = parts[0].strip().upper()
        confidence = parts[1].strip().lower()
        reason = parts[2].strip()
    else:
        # fallback: try to detect from text
        upper = raw.upper()
        if "SELL" in upper:
            action_raw = "SELL_T"
        elif "BUY" in upper:
            action_raw = "BUY_T"
        else:
            action_raw = "HOLD"
        confidence = "medium"
        reason = raw[:100]

    action_map = {"SELL_T": "sell_t", "BUY_T": "buy_t", "HOLD": "hold",
                  "SELL": "sell_t", "BUY": "buy_t"}
    action = action_map.get(action_raw, "hold")

    return AIDecision(action, reason, confidence, raw)
