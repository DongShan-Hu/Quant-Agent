"""AI 软风控裁判层：Python 规则触发后才唤醒，读上下文排雷，最后拍板。

按 PDF 设计：
  - 绝不让大模型算数学题：偏离度、RSI、涨速、比价差、历史胜率全由 Python 算好喂给它；
  - 它负责判断「良性分歧/滞涨补涨」还是「基本面利空/单边破位」，过滤死板规则容易踩的极端行情；
  - 输出 JSON：action BUY_T / SELL_T / PASS、confidence 0~100、止盈、止损、一句话理由；
  - confidence < ai_min_score（默认 75）一律 PASS —— 这条由代码强制，不靠模型自觉。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass

from . import llm

SYSTEM_PROMPT = """你是一位实战派A股日内T+0风控裁判，服务持有底仓、不能盯盘的用户。
量化硬规则（7~8项严苛条件）刚刚触发了一个做T信号，请结合盘面做最终风控打分：

核心裁判准则：
1. 严格区分【正T (BUY_T 先买后卖)】与【倒T (SELL_T 先卖后买)】：
   - 正T（急跌错杀/龙头补涨）：重点确认属于「盘中急跌超卖企稳/板块共振补涨」而非「基本面重大利空/大盘或板块单边崩盘破位」。
   - 倒T（脉冲衰竭）：本股日内翻红急拉、偏离分时均线且从高点回落，本质是「逢高锁定日内脉冲溢价、等回落均线接回」。不因对标龙头温和收红就机械否决正常倒T，但**必须警惕“主升浪/深V加速逼空”假衰竭**：
     * 若强联动行业ETF/大盘近5分钟仍在明显向上急拉，或行业ETF大涨且本股明显落后强龙头处于补涨前中段，或独立走势标的3分钟涨速仍强向上加速且买盘承接厚、RSI未超买，高偏离往往代表趋势加速而非见顶，应果断降分或给 PASS，严禁机械把“高偏离+高RSI”等同于 80+ 高分！
2. 对标联动度自适应（防错配对标误杀）：
   - 查看【联动比价】中的「龙头联动度」与「ETF联动度」。若联动系数 < 0.30（标为“对标脱钩-独立行情”），说明该对标标的当前与本股走势无关，严禁因对标龙头或ETF走弱而否决本股正T，也严禁因对标走强而否决本股倒T，必须以本股自身量价、VWAP偏离、3分钟涨速、RSI与盘口强弱为准。
3. 出场护栏与历史样本客观评估：
   - 系统已启用「三段式跨日护栏」（日内 {force_close} 前严守硬止损；{force_close} 未破止损的幸存单留仓跨日按目标价接回，次日 09:40 后启用宽止损，最多持有 2 个交易日）。
   - 【历史回测】仅统计近期本地有限样本，样本量少或单日未止盈不代表信号无效，切勿因小样本机械扣分，但也不可忽视盘中逆势加速风险。
4. 评分标准与校准纪律（0~100，统一表示「执行该笔做T的综合得分」）：
   - `< {min_score}`（PASS）：存在明显逆势逼空/单边破位、基本面利空或盘口方向严重冲突时直接否决，且 confidence 应给出低于 {min_score}（如 30~55）的低执行分，切勿把“放弃把握度”写成 70+ 高分；
   - `60~74`：硬规则达标、盘面无硬伤但存在一定顺势阻力或分歧的常规放行；
   - `75~84`：本股形态、盘口供需（正T托单/倒T抛压）与板块节奏三方共振、无明显逆势冲突的高质量信号；
   - `85~95`：仅限极高确定性、量价与盘口完全顺向共振的情形（严禁滥打 80+ 高分）。
   - 只能批准与触发方向一致的操作，否则 PASS。

只输出一个 JSON 对象：
{{"action": "BUY_T" 或 "SELL_T" 或 "PASS",
 "confidence": 0到100的整数（执行做T得分；PASS 时给 < {min_score} 的低分）,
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


def _corr_tag(val) -> str:
    try:
        if val is None or val != val:
            return "联动计算中"
        v = float(val)
    except (TypeError, ValueError):
        return "联动计算中"
    if v >= 0.50:
        return f"联动{v:+.2f}·强联动"
    if v >= 0.25:
        return f"联动{v:+.2f}·中等"
    return f"联动{v:+.2f}·对标脱钩-独立行情"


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
        lim = stat.get("avg_net_limit")
        net_txt = (f"含滑点平均净 {_f(stat['avg_net'])} / 限价零滑点净 {_f(lim)}"
                   if lim is not None else f"平均每次净 {_f(stat['avg_net'])}")
        lines.append(f"【历史回测】最近 {stat.get('days', '?')} 个交易日，该算子触发 {stat['n']} 次，"
                     f"先到 +{th['target_profit_rate']:.1%} 止盈 {stat['wins']} 次（胜率 {stat['win_rate']:.0%}）{avg_m}，"
                     f"{net_txt}；注：已启用三段式跨日护栏（次日可接回），短周期样本仅供参考，勿因样本少机械扣分")
    else:
        lines.append("【历史回测】该算子在近期本地分时库样本极少或未出现；已启用三段式跨日护栏（次日可接回），请按当前盘面形态客观评判")
    e_tag = _corr_tag(row.get("e_corr"))
    l_tag = _corr_tag(row.get("l_corr"))
    lines.append(f"【联动比价】{a.get('market_index_name', '大盘')} 涨跌 {_f(row.get('i_chg'))}，5分钟涨速 {_f(row.get('i_speed5'))}；"
                 f"{a.get('sector_etf_name', '行业ETF')}（{e_tag}）涨跌 {_f(row.get('e_chg'))}，偏离其均线 {_f(row.get('e_dev'))}，"
                 f"5分钟涨速 {_f(row.get('e_speed5'))}；对标龙头 {a.get('leader_name', '')}（{l_tag}）涨跌 {_f(row.get('l_chg'))}，"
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

    timeout 由 `ai_timeout_sec`（默认 30 秒）控制且 max_retries=0：总共最多
    两次尝试，把一次 AI 调用压在 `max_ai_latency_sec` 的预算内；瞬时错误
    重试一次，其余立即返回。
    """
    ok, err = llm.available(cfg)
    if not ok:
        return "", err
    last = ""
    for attempt in range(2):
        try:
            client = llm.client(cfg, timeout=float(cfg.get("ai_timeout_sec", 30)))
            resp = client.chat.completions.create(
                model=cfg["model"], temperature=0.1,
                max_tokens=int(cfg.get("ai_max_tokens", 1200)),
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


EXIT_REVIEW_PROMPT = """你是一位实战派A股日内做T持仓管理顾问，用户已实盘成交并处于持仓待了结状态。
系统底层的硬止损、保本线和移动回吐线由纯规则 3 秒自动盯盘守护，你只提供当前盘面的【出场节奏复核建议】，帮助用户判断是否应该改挂单价或切入移动追踪：

可选动作（四选一）：
- "HOLD"：继续按当前挂单/追踪计划持有；
- "AMEND_HANG"：冲高受阻或走弱，建议撤原挂单并微调改挂到 suggested_price（给出合理限价，不得劣于保本位，除非明显破位止损前减损）；
- "SWITCH_TRAIL"：脉冲很强且板块共振，建议撤原固定挂单，切入移动止盈追踪吃大波段；
- "TAKE_PROFIT"：当前动能明显见顶/反转，建议直接按现价落袋了结。

只输出一个 JSON 对象：
{{"action": "HOLD"|"AMEND_HANG"|"SWITCH_TRAIL"|"TAKE_PROFIT",
 "suggested_price": 建议改挂价数字或null,
 "confidence": 0到100的整数,
 "reason": "35字以内核心盘面理由"}}"""


def build_exit_context(now_hm: str, profile: dict, pos: dict, row: dict, quote: dict) -> str:
    buy = pos.get("side") == "BUY_T"
    px = float(quote.get("最新价") or row.get("close") or pos.get("fill") or 0)
    fill = float(pos.get("fill") or 0)
    fav = ((px / fill - 1.0) if buy else (1.0 - px / fill)) if (fill > 0 and px > 0) else 0.0
    cost_pct = float(pos.get("cost_pct") or 0.0)
    a = profile.get("anchors") or {}
    lines = [
        f"当前时间：{now_hm}",
        f"持仓标的：{profile.get('stock_name', pos.get('code'))}（{'正T 先买后卖' if buy else '倒T 先卖后买'} · 入场算子 {pos.get('op') or '--'}）",
        f"【持仓现状】成交成本 {fill:.3f}，现价 {px:.3f}（毛浮盈 {fav:+.2%}，真实往返费率 {cost_pct:.2%}，净约 {fav - cost_pct:+.2%}）；"
        f"持仓最高浮盈 +{float(pos.get('peak_fav_pct') or 0):.2%}（{pos.get('peak_price')} @ {str(pos.get('peak_at') or '')[11:19]}）",
        f"【当前计划】模式 {pos.get('mode', 'prehang')} / 阶段 {pos.get('stage_label', pos.get('stage', '--'))}；"
        f"当前挂单价 {pos.get('hang_price')}，保本微盈位 {pos.get('breakeven_price')}（{'已锁定' if pos.get('breakeven_armed') else '未激活'}），"
        f"当前防守线 {pos.get('active_stop')}，原硬止损 {pos.get('stop')}",
        f"【本股分时】涨跌 {_f(row.get('chg'))}，偏离VWAP {_f(row.get('dev'))}（VWAP {_f(row.get('vwap'), '{:.3f}')}），"
        f"1分钟RSI {_f(row.get('rsi'), '{:.0f}')}，3分钟涨速 {_f(row.get('speed3'))}，距日高 {_f(row.get('pullback'))}",
        f"【板块联动】{a.get('leader_name', '龙头')} 涨跌 {_f(row.get('l_chg'))} / 3分 {_f(row.get('l_speed3'))}（{_corr_tag(row.get('l_corr'))}）；"
        f"{a.get('sector_etf_name', 'ETF')} 涨跌 {_f(row.get('e_chg'))} / 5分 {_f(row.get('e_speed5'))}（{_corr_tag(row.get('e_corr'))}）；"
        f"{a.get('market_index_name', '大盘')} 涨跌 {_f(row.get('i_chg'))} / 5分 {_f(row.get('i_speed5'))}",
    ]
    book = quote.get("五档") or {}
    if book:
        bid = " ".join(f"{p}/{v}" for p, v in book.get("买", [])[:3])
        ask = " ".join(f"{p}/{v}" for p, v in book.get("卖", [])[:3])
        lines.append(f"【盘口】买一~三 {bid}；卖一~三 {ask}")
    lines.append("\n请给出出场复核 JSON。")
    return "\n".join(lines)


def parse_exit(raw: str) -> dict:
    text = (raw or "").strip()
    try:
        d = json.loads(text[text.find("{"): text.rfind("}") + 1])
    except (ValueError, TypeError):
        return {"action": "HOLD", "suggested_price": None, "confidence": 0,
                "reason": "", "note": "AI 出场复核回复不是 JSON"}
    action = str(d.get("action") or "HOLD").strip().upper()
    if action not in ("HOLD", "AMEND_HANG", "SWITCH_TRAIL", "TAKE_PROFIT"):
        action = "HOLD"
    try:
        conf = max(0, min(100, int(round(float(d.get("confidence") or 0)))))
    except (TypeError, ValueError):
        conf = 0
    sug = None
    if d.get("suggested_price") is not None:
        try:
            v = float(d["suggested_price"])
            if v > 0:
                sug = v
        except (TypeError, ValueError):
            sug = None
    return {
        "action": action,
        "suggested_price": sug,
        "confidence": conf,
        "reason": str(d.get("reason") or "")[:80],
        "note": "",
    }


def ask_exit(context: str, cfg: dict) -> tuple[str, str, str]:
    """调用可选独立的 `exit_ai_model`（留空则沿用正式裁判 `model`）做持仓出场复核。"""
    ok, err = llm.available(cfg)
    if not ok:
        return "", err, ""
    use_model = str(cfg.get("exit_ai_model") or "").strip() or str(cfg.get("model") or "")
    last = ""
    for attempt in range(2):
        try:
            client = llm.client(cfg, timeout=float(cfg.get("ai_timeout_sec", 30)))
            resp = client.chat.completions.create(
                model=use_model, temperature=0.1,
                max_tokens=min(int(cfg.get("ai_max_tokens", 1200)), 1200),
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": EXIT_REVIEW_PROMPT},
                    {"role": "user", "content": context},
                ],
            )
            return resp.choices[0].message.content or "", "", use_model
        except Exception as exc:
            last = f"{type(exc).__name__}: {str(exc)[:100]}"
            if attempt == 0 and _retryable(exc):
                time.sleep(0.5)
                continue
            break
    return "", last, use_model
