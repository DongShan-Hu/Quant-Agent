"""AI 软风控裁判层：Python 规则触发后才唤醒，读上下文排雷，最后拍板。

按 PDF 设计：
  - 绝不让大模型算数学题：偏离度、RSI、涨速、比价差、历史胜率全由 Python 算好喂给它；
  - 它负责判断「良性分歧/滞涨补涨」还是「基本面利空/单边破位」，过滤死板规则容易踩的极端行情；
  - 输出 JSON：action BUY_T / SELL_T / PASS、confidence 0~100、止盈、止损、一句话理由；
  - confidence < ai_min_score（默认 75）一律 PASS —— 这条由代码强制，不靠模型自觉。
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass

SYSTEM_PROMPT = """你是一位严苛的A股日内T+0风控交易员，原则是「宁可错过，绝不接飞刀」。

服务对象持有底仓、不能盯盘。量化规则刚刚触发了一个做T候选信号，你要做最后的风控裁判：
判断当前属于「良性分歧/滞涨补涨/流动性错杀」，还是「基本面利空/单边破位/系统性下跌」。

纪律：
- BUY_T = 先买后卖（正T）；SELL_T = 先卖后买（倒T）；当天 {force_close} 前必须把股数还原成底仓。
- 只能批准与触发方向一致的操作，否则 PASS。
- confidence 是你对「先到止盈、而不是先到止损」的把握（0~100），低于 {min_score} 分一律 PASS。这个分数会和实际结果逐条对账，要诚实。
- 只根据给出的数据判断，不要编造。

只输出一个 JSON 对象：
{{"action": "BUY_T" 或 "SELL_T" 或 "PASS",
 "confidence": 0到100的整数,
 "target_profit": 止盈幅度百分比数字（如 1.1 表示 +1.1%；PASS 填 null）,
 "stop_loss": 止损幅度百分比数字（如 1.5 表示反向 1.5%；PASS 填 null）,
 "reason": "30字以内核心逻辑（会推送到手机）"}}"""


@dataclass
class Verdict:
    action: str = "PASS"
    confidence: int = 0
    target_pct: float | None = None     # 0.011 = +1.1%
    stop_pct: float | None = None       # 0.015 = 反向 1.5%
    reason: str = ""
    note: str = ""                      # 代码侧备注：为什么被改成 PASS

    @property
    def approved(self) -> bool:
        return self.action in ("BUY_T", "SELL_T")

    def to_dict(self) -> dict:
        return asdict(self)


def _pct(v) -> float | None:
    """'1.1' / 1.1 / '+1.1%' / 0.011 -> 0.011"""
    if v is None:
        return None
    if isinstance(v, str):
        m = re.search(r"-?\d+(\.\d+)?", v)
        if not m:
            return None
        v = float(m.group())
    try:
        x = abs(float(v))
    except (TypeError, ValueError):
        return None
    if x == 0:
        return None
    return x / 100 if x >= 0.2 else x      # 0.2 以上当作百分数（0.2% 以下的止盈没有意义）


def parse(raw: str, expected_side: str, min_score: int, default_tp: float, default_sl: float) -> Verdict:
    text = raw.strip()
    try:
        d = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except (ValueError, TypeError):
        return Verdict(note="AI回复不是JSON", reason=raw[:30])
    action = str(d.get("action", "PASS")).strip().upper()
    try:
        conf = max(0, min(100, int(round(float(d.get("confidence", 0))))))
    except (TypeError, ValueError):
        conf = 0
    v = Verdict(action=action if action in ("BUY_T", "SELL_T", "PASS") else "PASS", confidence=conf,
                target_pct=_pct(d.get("target_profit")), stop_pct=_pct(d.get("stop_loss")),
                reason=str(d.get("reason") or "")[:60])
    if action not in ("BUY_T", "SELL_T", "PASS"):
        v.note = f"未知操作 {action[:10]}，按 PASS"
    if v.approved and v.action != expected_side:
        v.note, v.action = f"AI 给了 {v.action}，与触发方向 {expected_side} 相反，按 PASS", "PASS"
    if v.approved and v.confidence < min_score:
        v.note, v.action = f"置信度 {v.confidence} < {min_score}，按 PASS", "PASS"
    if v.approved:
        v.target_pct = v.target_pct or default_tp
        v.stop_pct = v.stop_pct or default_sl
        if not (0.003 <= v.target_pct <= 0.05 and 0.003 <= v.stop_pct <= 0.05):
            v.note = f"止盈{v.target_pct:.2%}/止损{v.stop_pct:.2%}超出合理范围，改用默认"
            v.target_pct, v.stop_pct = default_tp, default_sl
    return v


def _f(x, fmt="{:+.2%}") -> str:
    try:
        if x is None or x != x:
            return "-"
        return fmt.format(x)
    except (TypeError, ValueError):
        return "-"


def build_context(now_hm: str, profile: dict, op: str, side: str, row: dict, op_checks: list[dict],
                  stat: dict | None, quote: dict, news: list[tuple], th: dict) -> str:
    a = profile["anchors"]
    lines = [f"当前时间：{now_hm}",
             f"触发算子：{op}（{'正T 先买后卖' if side == 'BUY_T' else '倒T 先卖后买'}）",
             "",
             f"【底仓标的】{profile['stock_name']}：现价 {quote.get('最新价', '-')}，涨跌 {_f(row.get('chg'))}，"
             f"偏离分时均线 {_f(row.get('dev'))}，1分钟RSI {_f(row.get('rsi'), '{:.0f}')}，"
             f"3分钟涨速 {_f(row.get('speed3'))}，距日内高点 {_f(row.get('pullback'))}，"
             f"5分钟MA20 {_f(row.get('ma20_5m'), '{:.2f}')}，昨收 {quote.get('昨收', '-')}，"
             f"日内最低 {quote.get('最低', '-')}，量比 {quote.get('量比', '-')}",
             "【触发条件明细】" + "；".join(
                 f"{c['label']} {c['shown']}（要求 {c['need']}）{'✓' if c['ok'] else '✗'}" for c in op_checks)]
    if stat and stat.get("n"):
        avg_m = f"，平均 {stat['avg_minutes']:.0f} 分钟到止盈" if stat.get("avg_minutes") else ""
        lines.append(f"【历史回测】最近 {stat.get('days', '?')} 个交易日，该算子触发 {stat['n']} 次，"
                     f"先到 +{th['target_profit_rate']:.1%} 止盈 {stat['wins']} 次（胜率 {stat['win_rate']:.0%}）{avg_m}，"
                     f"平均每次净 {_f(stat['avg_net'])}" + ("；样本很少，仅供参考" if stat["n"] < 10 else ""))
    else:
        lines.append("【历史回测】该算子在本地分时库里还没有出现过，没有历史胜率")
    lines.append(f"【联动比价】{a.get('market_index_name', '大盘')} 涨跌 {_f(row.get('i_chg'))}，5分钟涨速 {_f(row.get('i_speed5'))}；"
                 f"{a.get('sector_etf_name', '行业ETF')} 涨跌 {_f(row.get('e_chg'))}，偏离其均线 {_f(row.get('e_dev'))}，"
                 f"5分钟涨速 {_f(row.get('e_speed5'))}；对标龙头 {a.get('leader_name', '')} 涨跌 {_f(row.get('l_chg'))}，"
                 f"3分钟涨速 {_f(row.get('l_speed3'))}，3分钟量比 {_f(row.get('l_vol_ratio3'), '{:.1f}')}，"
                 f"距日内高点 {_f(row.get('l_pullback'))}；底仓落后龙头 {_f((row.get('l_chg') or 0) - (row.get('chg') or 0))}")
    book = quote.get("五档") or {}
    if book:
        bid = " ".join(f"{p}/{v}" for p, v in book.get("买", [])[:3])
        ask = " ".join(f"{p}/{v}" for p, v in book.get("卖", [])[:3])
        lines.append(f"【盘口】买一~三 {bid}；卖一~三 {ask}；外盘/内盘 {quote.get('外盘_手', '-')}/{quote.get('内盘_手', '-')} 手")
    lines.append("【最新资讯】" + ("；".join(f"{t:%m-%d %H:%M} {title}" for t, title in news) if news else "无"))
    lines.append("\n请判断并按 JSON 输出。")
    return "\n".join(lines)


def _retryable(exc: Exception) -> bool:
    """只重试瞬时错误；鉴权/参数错误重试也没用，还会拖慢盯盘。"""
    name = type(exc).__name__
    if name in ("APITimeoutError", "APIConnectionError", "RateLimitError", "InternalServerError"):
        return True
    status = getattr(exc, "status_code", None)
    return status in (429, 500, 502, 503, 504)


def ask(context: str, cfg: dict) -> tuple[str, str]:
    """返回 (原始回复, 错误)。不抛异常，盯盘不能因为一次 API 失败就停。

    timeout=20 且 max_retries=0：总共最多两次尝试，把一次 AI 调用压在
    `max_ai_latency_sec` 的预算内；瞬时错误重试一次，其余立即返回。
    """
    from openai import OpenAI

    key = os.getenv("DEEPSEEK_API_KEY", "")
    if not key:
        return "", "未配置 DEEPSEEK_API_KEY"
    last = ""
    for attempt in range(2):
        try:
            client = OpenAI(api_key=key, base_url="https://api.deepseek.com/v1",
                            timeout=20, max_retries=0)
            resp = client.chat.completions.create(
                model=cfg["model"], temperature=0.1, max_tokens=300,
                response_format={"type": "json_object"},
                messages=[{"role": "system", "content": SYSTEM_PROMPT.format(
                    force_close=cfg["force_close_at"], min_score=cfg["ai_min_score"])},
                    {"role": "user", "content": context}])
            return resp.choices[0].message.content or "", ""
        except Exception as exc:
            last = f"{type(exc).__name__}: {str(exc)[:100]}"
            if attempt == 0 and _retryable(exc):
                time.sleep(0.5)
                continue
            break
    return "", last
