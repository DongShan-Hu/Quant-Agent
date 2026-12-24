"""推送：飞书自定义机器人（带颜色的交互卡片）、企业微信机器人（markdown）、Server酱（微信）。

通道地址在网页上填（存到 data/ai_watch.json 的 push 段），也可以放 .env：
    QO_PUSH_FEISHU_WEBHOOK / QO_PUSH_WECOM_WEBHOOK / QO_PUSH_SERVERCHAN_KEY
"""
from __future__ import annotations

import os
import smtplib
import ssl
import sys
import time
import html as html_lib
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate

import requests

from ..log import get_logger
from . import costs

logger = get_logger(__name__)

_ENV = {"feishu_webhook": "QO_PUSH_FEISHU_WEBHOOK", "wecom_webhook": "QO_PUSH_WECOM_WEBHOOK",
        "serverchan_key": "QO_PUSH_SERVERCHAN_KEY"}
NAMES = {"feishu_webhook": "飞书", "wecom_webhook": "企业微信", "serverchan_key": "Server酱",
         "email": "QQ邮箱"}

_EMAIL_COLORS = {
    "red": "#B42318",
    "green": "#047857",
    "orange": "#B54708",
    "blue": "#175CD3",
    "grey": "#475467",
}


def _h(value) -> str:
    return html_lib.escape(str(value if value is not None else ""))


def _email_shell(title: str, accent: str, body: str, preheader: str = "") -> str:
    """邮件 HTML 外壳：inline CSS + table 布局，兼容 QQ 邮箱 / Apple Mail / Gmail。"""
    responsive_style = (
        '<style>'
        '@media only screen and (max-width:480px){'
        '.email-wrap{padding:12px 8px !important;}'
        '.email-header{padding:20px 18px 6px 18px !important;}'
        '.email-body{padding:6px 18px 22px 18px !important;}'
        '.email-footer{padding:14px 18px !important;}'
        '.email-title{font-size:20px !important;}'
        '.email-hero{padding:14px 14px !important;}'
        '.email-price{font-size:28px !important;}'
        '.email-score{font-size:21px !important;}'
        '.email-value{font-size:15px !important;}'
        '.email-quote,.email-action{padding:12px 13px !important;}'
        '}'
        '</style>'
    )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="x-apple-disable-message-reformatting">'
        '<meta name="format-detection" content="telephone=no">'
        f'<title>{_h(title)}</title>'
        + responsive_style + '</head>'
        '<body style="margin:0;padding:0;background:#F4F6F8;color:#1F2937;width:100%;'
        '-webkit-text-size-adjust:100%;-ms-text-size-adjust:100%;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;"
        '">'
        f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent;">{_h(preheader)}</div>'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#F4F6F8;">'
        '<tr><td align="center" class="email-wrap" style="padding:16px 8px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="max-width:600px;background:#FFFFFF;border-radius:14px;overflow:hidden;border:1px solid #E4E7EC;">'
        f'<tr><td style="height:5px;background:{accent};line-height:5px;font-size:0;">&nbsp;</td></tr>'
        '<tr><td class="email-header" style="padding:22px 22px 6px 22px;">'
        '<div style="font-size:10px;letter-spacing:1.3px;color:#667085;font-weight:700;">'
        'QUANT·T0 / 实盘做T工作台</div>'
        f'<div class="email-title" style="font-size:20px;line-height:1.35;color:#1F2937;font-weight:700;'
        f'margin-top:7px;">{_h(title)}</div>'
        '</td></tr>'
        f'<tr><td class="email-body" style="padding:6px 22px 24px 22px;">{body}</td></tr>'
        '<tr><td class="email-footer" style="padding:14px 22px;background:#F8FAFC;border-top:1px solid #E4E7EC;'
        'color:#475467;font-size:12px;line-height:1.65;">'
        '提醒信号，不是投资建议；系统不会自动下单，最终由你确认。'
        '</td></tr></table></td></tr></table></body></html>'
    )


def _email_grid(items: list[tuple[str, str]]) -> str:
    rows = []
    for idx, (label, value) in enumerate(items):
        border = "border-bottom:1px solid #EEF2F6;" if idx < len(items) - 1 else ""
        rows.append(
            '<tr>'
            '<td width="38%" valign="top" style="padding:11px 0;'
            f'{border}font-size:12px;line-height:1.55;color:#475467;">{_h(label)}</td>'
            '<td width="62%" valign="top" align="right" style="padding:11px 0;'
            f'{border}font-size:15px;line-height:1.55;color:#1F2937;font-weight:600;'
            'word-break:break-word;">'
            f'<span class="email-value">{_h(value)}</span></td>'
            '</tr>'
        )
    return (
        '<table role="presentation" class="email-grid" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="border-collapse:collapse;margin:12px 0 0 0;">'
        + ''.join(rows) + '</table>'
    )


def _email_hero(accent: str, tint: str, border: str, eyebrow: str,
                price_text: str, score_text: str, score_label: str = "AI 置信度") -> str:
    return (
        f'<div class="email-hero" style="background:{tint};border:1px solid {border};border-radius:12px;'
        'padding:15px 16px;">'
        f'<div style="font-size:11px;font-weight:700;color:{accent};letter-spacing:.4px;line-height:1.45;">'
        f'{_h(eyebrow)}</div>'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:8px;">'
        '<tr><td valign="bottom">'
        '<div style="font-size:11px;color:#475467;line-height:1.4;">触发价</div>'
        f'<div class="email-price" style="font-size:30px;line-height:1.2;font-weight:700;color:#1F2937;">'
        f'{_h(price_text)}</div>'
        '</td><td align="right" valign="bottom">'
        f'<div style="font-size:11px;color:#475467;line-height:1.4;">{_h(score_label)}</div>'
        '<div class="email-score" style="font-size:22px;line-height:1.2;font-weight:700;color:#1F2937;">'
        f'{_h(score_text)}<span style="font-size:12px;color:#667085;font-weight:500;"> / 100</span></div>'
        '</td></tr></table></div>'
    )


def _email_quote(label: str, text: str, accent: str) -> str:
    return (
        f'<div class="email-quote" style="background:#F8FAFC;border-left:3px solid {accent};border-radius:0 8px 8px 0;'
        'padding:12px 14px;margin-top:14px;">'
        f'<div style="font-size:12px;color:#475467;font-weight:700;">{_h(label)}</div>'
        f'<div style="font-size:14px;line-height:1.75;color:#344054;margin-top:4px;'
        f'white-space:pre-line;">{_h(text)}</div>'
        '</div>'
    )


def _email_action(title: str, text: str) -> str:
    return (
        '<div class="email-action" style="background:#1D2939;border-radius:12px;padding:14px 16px;margin-top:14px;">'
        f'<div style="font-size:12px;font-weight:700;color:#B3BDCC;letter-spacing:.5px;">{_h(title)}</div>'
        f'<div style="font-size:14px;line-height:1.75;color:#F2F4F7;margin-top:5px;'
        f'white-space:pre-line;">{_h(text)}</div>'
        '</div>'
    )


def _qty_text(shares) -> str:
    try:
        sh = int(shares)
    except (TypeError, ValueError):
        return ""
    if sh <= 0:
        return ""
    if sh % 100 == 0:
        return f"{sh // 100} 手（{sh} 股）"
    return f"{sh} 股"


def _signal_email_html(sig: dict, title: str) -> str:
    buy = sig["side"] == "BUY_T"
    accent = _EMAIL_COLORS["red"] if buy else _EMAIL_COLORS["green"]
    tint, border = ("#FEF3F2", "#FECDCA") if buy else ("#ECFDF3", "#A6F4C5")
    side_label = "BUY_T · 正T低吸（先买后卖）" if buy else "SELL_T · 倒T高抛（先卖后买）"
    code = sig.get("code")
    price = float(sig["price"])
    target = float(sig["target"])
    stop = float(sig["stop"])
    tp = target / price - 1
    sl = stop / price - 1
    if sig.get("win_rate") is not None:
        sample = "样本外" if sig.get("out_of_sample") else "规则回放"
        hist = f"{sig['win_rate']:.0%}（{sig.get('hist_n') or 0} 次，{sample}）"
    else:
        hist = "暂无历史样本"
    items = [
        ("触发算子", sig.get("op") or "--"),
        ("止盈/接回价", f"{_fmt_price(target, code)}（{tp:+.2%}）"),
        ("止损价", f"{_fmt_price(stop, code)}（{sl:+.2%}）"),
    ]
    if sig.get("breakeven_price") is not None:
        items.append(("真实保本微盈位", _fmt_price(sig.get("breakeven_price"), code)))
    items.extend([
        ("有效至", sig.get("valid_until") or "--"),
        ("VWAP 偏离", f"{float(sig.get('dev') or 0):+.2%}"),
        ("落后龙头", f"{float(sig.get('spread') or 0):+.2%}"),
        ("历史胜率", hist),
    ])
    if sig.get("shares"):
        amt = float(sig.get("notional") or (price * int(sig["shares"])))
        items.append(("建议做T仓位", f"{_qty_text(sig['shares'])} · 约 ¥{amt:,.0f}"))
    if sig.get("cost_pct") is not None:
        fee_desc = "ETF免印花税，限价0滑点" if costs.is_etf(code) else "万五最低5元+印花税，限价0滑点"
        items.append(("估算往返成本", f"{float(sig['cost_pct']):.2%}（{fee_desc}）"))
    tail = (
        f"成交后立即挂好 {_fmt_price(target, code)} 的{'卖出' if buy else '买入'}限价单（0滑点）；"
        f"硬止损 {_fmt_price(stop, code)}；若暂未在网页点确认，系统将先按触发价自动参考跟踪并推送动态改挂/保本提醒。"
    )
    body = (
        _email_hero(accent, tint, border, side_label, _fmt_price(price, code), str(int(sig.get("score") or 0)))
        + _email_grid(items)
        + '<div style="font-size:12px;color:#667085;line-height:1.6;margin-top:8px;">'
          '历史胜率为本地分钟回放口径，不含五档盘口；样本少时仅作参考。</div>'
        + _email_quote("AI 判词", sig.get("reason") or "--", accent)
        + _email_action("现在要做的", tail)
    )
    return _email_shell(title, accent, body, preheader=f"{side_label} {sig['name']} {sig['code']} 触发价 {_fmt_price(price, code)}")


def _is_explicit_pass_warn(sig: dict) -> bool:
    """判断是否为 AI 主动否决（action=PASS 且给出 >= 门槛的高参考分，而非低于门槛的低分）。"""
    if bool(sig.get("ai_approved")):
        return False
    action = str(sig.get("ai_action") or "").strip().upper()
    if action != "PASS":
        return False
    try:
        score = int(sig.get("score") or 0)
        min_score = int(sig.get("ai_min_score") if sig.get("ai_min_score") is not None else 60)
    except (TypeError, ValueError):
        return False
    return score >= min_score


def _warn_email_html(sig: dict, title: str) -> str:
    ai_ok = bool(sig.get("ai_approved"))
    ai_unavail = bool(sig.get("ai_unavailable"))
    explicit_pass = (not ai_unavail) and _is_explicit_pass_warn(sig)
    accent = _EMAIL_COLORS["orange"]
    if ai_unavail:
        eyebrow = "规则已触发 · 正式 AI 不可用，已降级为规则预警"
    elif ai_ok:
        eyebrow = "规则已触发 · AI 已认可，等待复核"
    elif explicit_pass:
        eyebrow = "规则已触发 · AI 主动否决（PASS），需人工判断"
    else:
        eyebrow = "规则已触发 · AI 评分不足，需人工判断"
    code = sig.get("code")
    price = float(sig["price"])
    target = float(sig["target"]) if sig.get("target") is not None else None
    stop = float(sig["stop"]) if sig.get("stop") is not None else None
    items = [
        ("触发算子", sig.get("op") or "--"),
        ("默认止盈价", _fmt_price(target, code) if target is not None else "--"),
        ("默认止损价", _fmt_price(stop, code) if stop is not None else "--"),
    ]
    if sig.get("breakeven_price") is not None:
        items.append(("真实保本微盈位", _fmt_price(sig.get("breakeven_price"), code)))
    items.extend([
        ("有效至", sig.get("valid_until") or "--"),
        ("VWAP 偏离", f"{float(sig.get('dev') or 0):+.2%}"),
        ("落后龙头", f"{float(sig.get('spread') or 0):+.2%}"),
    ])
    if sig.get("shares"):
        amt = float(sig.get("notional") or (price * int(sig["shares"])))
        items.append(("建议做T仓位", f"{_qty_text(sig['shares'])} · 约 ¥{amt:,.0f}"))
    if ai_unavail:
        err_s = str(sig.get("ai_error") or sig.get("reason") or "正式模型异常或无可用备用线路")[:140]
        note = (
            f"故障原因：{err_s}\n"
            "量化硬规则已全部达标，但正式 AI 审核当前不可用，系统已按规则分档算出默认预挂/保本/止损价供人工复核（同算子冷却期内仅提醒一次）。"
        )
        action = (
            "1）请先到工作台检查盘口与板块，若确认执行，可在【忽略AI · 我已成交】或「06 今日信号」点【我跟了这笔】开启陪跑；\n"
            "2）同时请到【系统设置 → 模型路由】检查额度或切换健康模型。"
        )
    elif ai_ok:
        note = (
            f"复核原因：{sig.get('soft_reason') or '价格小幅漂移或跨分钟波动'}\n"
            f"AI 判词：{sig.get('reason') or '--'}\n"
            "规则与 AI 均认可方向，但触发了追价/时效复核拦截。"
        )
        action = (
            "回到工作台，在【仍按规则确认】或「06 今日信号」点【我跟了这笔】填成交价与手数即可开启陪跑。\n"
            f"参考有效截止：{sig.get('valid_until') or '--'}；不要直接按邮件价格追单。"
        )
    elif explicit_pass:
        note = (
            f"AI 否决理由：{sig.get('reason') or 'AI 判断盘面风险偏大并主动否决'}\n"
            f"量化硬规则已全部达标，但 AI 主动给出 PASS（否决参考分 {int(sig.get('score') or 0)}），未自动放行。"
        )
        action = (
            "回到工作台核对盘口与板块，若确认仍要执行，可在【忽略AI · 我已成交】或「06 今日信号」点【我跟了这笔】开启陪跑。\n"
            f"参考有效截止：{sig.get('valid_until') or '--'}；不要直接按邮件价格追单。"
        )
    else:
        note = (
            f"AI 提示：{sig.get('reason') or '评分低于自动放行线'}\n"
            "量化硬规则已全部达标，但 AI 评分低于阈值，未自动放行。"
        )
        action = (
            "回到工作台，在【忽略AI · 我已成交】或「06 今日信号」点【我跟了这笔】填成交价与手数即可开启陪跑。\n"
            f"参考有效截止：{sig.get('valid_until') or '--'}；不要直接按邮件价格追单。"
        )
    score_label = "AI 状态" if ai_unavail else ("否决参考" if explicit_pass else "AI 评分")
    score_text = "不可用" if ai_unavail else str(int(sig.get("score") or 0))
    body = (
        _email_hero(accent, "#FFFAEB", "#FEDF89", eyebrow, _fmt_price(price, code),
                    score_text, score_label=score_label)
        + _email_grid(items)
        + _email_quote("为什么需要你看一眼", note, accent)
        + _email_action("这不是自动放行信号", action)
    )
    return _email_shell(title, accent, body, preheader=f"规则预警 {sig['name']} {sig['code']} 触发价 {_fmt_price(price, code)}")


def _plain_email_html(title: str, text: str, color: str) -> str:
    accent = _EMAIL_COLORS.get(color, _EMAIL_COLORS["blue"])
    body_text = text
    if body_text.startswith(title):
        body_text = body_text[len(title):].lstrip("\n")
    body = (
        f'<div style="font-size:15px;line-height:1.9;color:#344054;white-space:pre-line;">{_h(body_text)}</div>'
    )
    return _email_shell(title, accent, body, preheader=body_text[:80])


def _fmt_price(val, code: str | None = None) -> str:
    try:
        dec = costs.tick_decimals(code)
        return f"¥{float(val):.{dec}f}"
    except (TypeError, ValueError):
        return "--"


def _exit_alert_email_html(info: dict, email_title: str) -> str:
    color = str(info.get("color") or "blue")
    accent = _EMAIL_COLORS.get(color, _EMAIL_COLORS["blue"])
    tint_map = {
        "red": ("#FEF3F2", "#FECDCA"),
        "orange": ("#FFFAEB", "#FEDF89"),
        "green": ("#ECFDF3", "#ABEFC6"),
        "grey": ("#F2F4F7", "#D0D5DD"),
        "blue": ("#EFF8FF", "#B2DDFF"),
    }
    tint, border = tint_map.get(color, tint_map["blue"])
    code = info.get("code")
    side_cn = "正T先买后卖" if info.get("side") == "BUY_T" else "倒T先卖后买"
    eyebrow = f"{info.get('badge') or '持仓动态出场'} · {side_cn} · {info.get('op') or '--'}"
    hero_price = _fmt_price(info.get("hero_price") or info.get("price"), code)
    net_pct = info.get("net_pct")
    score_text = f"{float(net_pct):+.2%}" if net_pct is not None else (str(info.get("stage_label") or "陪跑中"))
    score_label = "当前净浮盈" if net_pct is not None else "持仓状态"

    items: list[tuple[str, str]] = [
        ("当前现价 / 成交成本", f"{_fmt_price(info.get('price'), code)} / {_fmt_price(info.get('fill'), code)}"),
    ]
    if info.get("shares"):
        items.append(("持仓仓位", _qty_text(info["shares"])))
    if info.get("hang_price") is not None:
        items.append(("当前券商挂单价", _fmt_price(info.get("hang_price"), code)))
    if info.get("suggested_hang") is not None:
        items.append(("建议改挂新价格", _fmt_price(info.get("suggested_hang"), code)))
    if info.get("active_stop") is not None:
        lbl = "动态保本/追踪防守线" if info.get("breakeven_armed") or info.get("mode") == "trailing" else "初始硬止损线"
        items.append((lbl, _fmt_price(info.get("active_stop"), code)))
    if info.get("breakeven_price") is not None:
        fee_s = f"（真实费率 {float(info['cost_pct']):.2%}）" if info.get("cost_pct") is not None else ""
        items.append(("真实保本微盈位", f"{_fmt_price(info.get('breakeven_price'), code)}{fee_s}"))
    if info.get("peak_price") is not None and info.get("peak_fav_pct") is not None:
        items.append(("持仓最高浮盈", f"+{float(info['peak_fav_pct']):.2%}（{_fmt_price(info.get('peak_price'), code)}）"))

    action_text = str(info.get("action_text") or info.get("text") or "")
    body = (
        _email_hero(accent, tint, border, eyebrow, hero_price, score_text, score_label=score_label)
        + _email_grid(items)
        + _email_action(str(info.get("action_title") or "现在怎么做"), action_text)
    )
    pre = f"{info.get('name', '')} {code or ''} · {info.get('badge') or '持仓提醒'} · {hero_price}"
    return _email_shell(email_title, accent, body, preheader=pre)


def exit_alert_message(info: dict) -> dict:
    """持仓陪跑「先挂再纠正」全流程邮件/卡片消息（预挂建仓、保本锁定、改挂建议、转追踪、移动/保护止盈、止损）。"""
    code = info.get("code") or ""
    name = info.get("name") or code
    title = str(info.get("title") or f"📌 {name} ({code}) 持仓动态提醒")
    color = str(info.get("color") or "blue")
    text = str(info.get("text") or "")
    side_cn = "正T" if info.get("side") == "BUY_T" else "倒T"
    lines = [
        title,
        f"标的：{name} ({code}) · {side_cn} · 成本 {_fmt_price(info.get('fill'), code)}"
        + (f" · {_qty_text(info['shares'])}" if info.get("shares") else ""),
    ]
    if info.get("price"):
        lines.append(f"现价：{_fmt_price(info.get('price'), code)}")
    if info.get("hang_price") is not None:
        lines.append(f"当前挂单价：{_fmt_price(info.get('hang_price'), code)}")
    if info.get("suggested_hang") is not None:
        lines.append(f"建议改挂价：{_fmt_price(info.get('suggested_hang'), code)}")
    if info.get("active_stop") is not None:
        lines.append(f"动态防守线：{_fmt_price(info.get('active_stop'), code)}")
    if info.get("breakeven_price") is not None:
        fee_s = f"（真实费率 {float(info['cost_pct']):.2%}）" if info.get("cost_pct") is not None else ""
        lines.append(f"保本微盈位：{_fmt_price(info.get('breakeven_price'), code)}{fee_s}")
    lines.append(f"建议动作：{text}")
    full_text = "\n".join(lines)
    card = {"msg_type": "interactive", "card": {
        "header": {"template": color, "title": {"tag": "plain_text", "content": title}},
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": full_text}}],
    }}
    email_subject = str(info.get("email_subject") or title)
    email_title = f"{info.get('badge') or '持仓陪跑'} · {name} {code}"
    return {
        "title": title,
        "text": full_text,
        "feishu": card,
        "email_subject": email_subject,
        "email_html": _exit_alert_email_html(info, email_title),
    }


def email_ready(cfg: dict) -> bool:
    p = cfg.get("push", {})
    return bool(p.get("email_user") and p.get("email_auth_code"))


def targets(cfg: dict) -> dict[str, str]:
    push = cfg.get("push", {})
    out = {k: (push.get(k) or os.getenv(env, "")) for k, env in _ENV.items() if push.get(k) or os.getenv(env)}
    if email_ready(cfg):
        out["email"] = push.get("email_to") or push.get("email_user")
    return out


# --------------------------------------------------------------------------- #
# 消息体
# --------------------------------------------------------------------------- #
def signal_message(sig: dict) -> dict:
    """sig: name, code, side, price, target, stop, dev, spread, win_rate, hist_n, score, reason, op, valid_until"""
    buy = sig["side"] == "BUY_T"
    title = f"🎯 [{'正T低吸信号' if buy else '倒T高抛信号'}] {sig['name']} ({sig['code']})"
    side_label = "正T低吸" if buy else "倒T高抛"
    email_title = f"{side_label} · {sig['name']} {sig['code']}"
    email_subject = f"【{side_label}】{sig['name']} {sig['code']} · ¥{sig['price']:.2f} · AI {sig['score']}"
    hist = (f"{sig['win_rate']:.0%}（{sig['hist_n']}次样本）" if sig.get("win_rate") is not None
            else "暂无历史样本")
    sample = "样本外" if sig.get("out_of_sample") else "样本内/规则回放"
    fields = [
        ("当前触发价", f"¥{sig['price']:.2f}"),
        (f"目标{'止盈卖出' if buy else '接回'}价", f"¥{sig['target']:.2f}（{(sig['target'] / sig['price'] - 1):+.2%}）"),
        ("分时均线偏离", f"{sig['dev']:+.2%}"),
        ("落后对标龙头", f"{sig['spread']:+.2%}"),
        (f"规则历史胜率（{sample}，回放不含五档）", hist),
        ("AI 风控置信度", f"{sig['score']} / 100"),
    ]
    if sig.get("shares"):
        amt = float(sig.get("notional") or (float(sig["price"]) * int(sig["shares"])))
        fields.append(("建议做T仓位", f"{_qty_text(sig['shares'])}（约 ¥{amt:,.0f}）"))
    if sig.get("breakeven_price") is not None:
        fields.append(("真实保本微盈位", _fmt_price(sig.get("breakeven_price"), sig.get("code"))))
    if sig.get("cost_pct") is not None:
        basis = (f"按 ¥{sig['notional']:,.0f} 名义金额" if sig.get("notional")
                 else "按默认 2 万元名义金额")
        fee_desc = "ETF免印花税，限价挂单0滑点" if costs.is_etf(sig.get("code")) else "含佣金/印花税/过户费"
        fields.append(("估算往返成本", f"{sig['cost_pct']:.2%}（{basis}，{fee_desc}）"))
    tail = (f"成交后请立即挂好 ¥{sig['target']:.2f} 的{'卖出' if buy else '买入'}条件单；"
            f"失效价 ¥{sig['stop']:.2f}；{sig['valid_until']} 前没成交就放弃，绝不追。")
    text_lines = [title, f"算子：{sig['op']}"] + [f"{k}：{v}" for k, v in fields] + \
                 [f"AI 判词：{sig['reason']}", f"铁律：{tail}", "（提醒信号，不是投资建议）"]
    card = {"msg_type": "interactive", "card": {
        "header": {"template": "red" if buy else "green", "title": {"tag": "plain_text", "content": title}},
        "elements": [
            {"tag": "div", "fields": [{"is_short": True, "text": {"tag": "lark_md", "content": f"**{k}**\n{v}"}}
                                      for k, v in fields]},
            {"tag": "hr"},
            {"tag": "div", "text": {"tag": "lark_md",
                                    "content": f"**💡 AI 实时判词（{sig['op']}）**：\n{sig['reason']}\n*（铁律：{tail}）*"}},
            {"tag": "note", "elements": [{"tag": "plain_text", "content": "提醒信号，不是投资建议；下不下单你决定"}]},
        ]}}
    return {"title": title, "text": "\n".join(text_lines), "feishu": card,
            "email_subject": email_subject, "email_html": _signal_email_html(sig, email_title)}


def plain_message(title: str, text: str, color: str = "blue") -> dict:
    card = {"msg_type": "interactive", "card": {
        "header": {"template": color, "title": {"tag": "plain_text", "content": title}},
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": text}}]}}
    return {"title": title, "text": f"{title}\n{text}", "feishu": card,
            "email_subject": title, "email_html": _plain_email_html(title, text, color)}


def rule_warn_message(sig: dict) -> dict:
    """方案 A+B 双轨：量化硬规则已命中，AI 低分/主动否决/不可用或发生微幅漂移/跨分钟复核时的预警卡片（保留人工确认权）。"""
    buy = sig["side"] == "BUY_T"
    ai_ok = bool(sig.get("ai_approved"))
    ai_unavail = bool(sig.get("ai_unavailable"))
    explicit_pass = (not ai_unavail) and _is_explicit_pass_warn(sig)
    code = sig.get("code")
    px_s = _fmt_price(sig["price"], code)
    if ai_unavail:
        title = f"⚠️ [{'正T低吸' if buy else '倒T高抛'}规则触发 · AI不可用降级预警] {sig['name']} ({sig['code']}) {px_s}"
    elif ai_ok:
        title = f"⚠️ [{'正T低吸' if buy else '倒T高抛'}规则触发 · AI {sig['score']}分待复核] {sig['name']} ({sig['code']}) {px_s}"
    elif explicit_pass:
        title = f"⚠️ [{'正T低吸' if buy else '倒T高抛'}规则触发 · AI主动否决(PASS)] {sig['name']} ({sig['code']}) {px_s}"
    else:
        title = f"⚠️ [{'正T低吸' if buy else '倒T高抛'}规则触发 · AI预警 {sig['score']}分] {sig['name']} ({sig['code']}) {px_s}"
    warn_label = "规则降级" if ai_unavail else ("规则复核" if ai_ok else "规则预警")
    email_title = f"{warn_label} · {sig['name']} {sig['code']}"
    if ai_unavail:
        email_subject = f"【{warn_label}】{sig['name']} {sig['code']} · {px_s} · AI 不可用"
    elif explicit_pass:
        email_subject = f"【{warn_label}】{sig['name']} {sig['code']} · {px_s} · AI 主动否决({sig['score']})"
    else:
        email_subject = f"【{warn_label}】{sig['name']} {sig['code']} · {px_s} · AI {sig['score']}"
    if ai_unavail:
        ai_field = ("AI 审核状态", "不可用（规则降级预警）")
    elif explicit_pass:
        ai_field = ("AI 裁决", f"主动否决 PASS（参考分 {sig['score']} / 100）")
    else:
        ai_field = ("AI 预警评分", f"{sig['score']} / 100")
    fields = [
        ("触发算子", sig["op"]),
        ("当前触发价", px_s),
        ("默认止盈价", _fmt_price(sig["target"], code)),
        ("默认止损价", _fmt_price(sig["stop"], code)),
        ai_field,
        ("分时均线偏离", f"{sig['dev']:+.2%}"),
    ]
    if sig.get("shares"):
        amt = float(sig.get("notional") or (float(sig["price"]) * int(sig["shares"])))
        fields.append(("建议做T仓位", f"{_qty_text(sig['shares'])}（约 ¥{amt:,.0f}）"))
    if sig.get("breakeven_price") is not None:
        fields.append(("真实保本微盈位", _fmt_price(sig.get("breakeven_price"), code)))
    if ai_unavail:
        err_s = str(sig.get("ai_error") or sig.get("reason") or "正式模型异常或无可用备用线路")[:140]
        note_txt = (
            f"AI 故障：{err_s}\n"
            f"量化硬规则已全部达标，但正式 AI 审核当前不可用；系统已按规则算出默认三价供人工复核，"
            f"如确认执行可在工作台点击【忽略AI · 我已成交】建仓（参考有效截止 {sig['valid_until']}），并请及时检查模型设置。"
        )
    elif ai_ok:
        note_txt = (
            f"复核原因：{sig.get('soft_reason') or '价格小幅漂移或跨分钟波动'}\n"
            f"AI 判词：{sig.get('reason') or '--'}\n"
            f"规则与 AI 均认可方向，但触发了追价/时效复核拦截；如仍认可当前价位，可在工作台点击【仍按规则确认】建仓"
            f"（参考有效截止 {sig['valid_until']}）。"
        )
    elif explicit_pass:
        note_txt = (
            f"AI 否决理由：{sig.get('reason') or 'AI 判断盘面存在逆势/补涨风险并主动否决'}\n"
            f"量化硬规则已全部达标，但 AI 主动给出 PASS（否决参考分 {sig['score']}）未自动放行；"
            f"如人工核对后仍决定执行，可在工作台点击【忽略AI · 我已成交】建仓（参考有效截止 {sig['valid_until']}）。"
        )
    else:
        note_txt = (
            f"AI 提示：{sig.get('reason') or '评分低于自动放行线'}\n"
            f"量化硬规则已全部达标，但 AI 评分低于阈值未自动放行；可在工作台点击【忽略AI · 我已成交】人工确认建仓"
            f"（参考有效截止 {sig['valid_until']}）。"
        )
    text_lines = [title] + [f"{k}：{v}" for k, v in fields] + [note_txt]
    card = {"msg_type": "interactive", "card": {
        "header": {"template": "orange", "title": {"tag": "plain_text", "content": title}},
        "elements": [
            {"tag": "div", "fields": [{"is_short": True, "text": {"tag": "lark_md", "content": f"**{k}**\n{v}"}}
                                      for k, v in fields]},
            {"tag": "hr"},
            {"tag": "div", "text": {"tag": "lark_md", "content": note_txt}},
        ]}}
    return {"title": title, "text": "\n".join(text_lines), "feishu": card,
            "email_subject": email_subject, "email_html": _warn_email_html(sig, email_title)}


# --------------------------------------------------------------------------- #
# 发送
# --------------------------------------------------------------------------- #
def _echo(text: str) -> None:
    """Windows 控制台是 GBK，打印 emoji 会抛 UnicodeEncodeError —— 实测把推送整个打断过。"""
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"), flush=True)


_LAST_GOOD_SMTP: dict[str, tuple[int, bool, float]] = {}
_SMTP_CACHE_TTL_SEC = 1800.0
_SMTP_TIMEOUT_SEC = 6.0


def _email_attempts(port: int, preferred: tuple[int, bool] | None = None) -> list[tuple[int, bool]]:
    """构造 SMTP 发送尝试顺序：首次失败立即切换 465/587 备选端口，避免在同一阻塞端口连续卡死 20~30 秒。"""
    use_ssl = (port == 465)
    alt = (465, True) if port == 587 else ((587, False) if port == 465 else None)
    seq: list[tuple[int, bool]] = []
    if preferred is not None:
        seq.append(preferred)
    if (port, use_ssl) not in seq:
        seq.append((port, use_ssl))
    if alt is not None and alt not in seq:
        seq.append(alt)
    # 两个端口都失败时再给首选端口最后一次瞬时重试机会
    seq.append(seq[0])
    return seq


def _send_email_once(host: str, port: int, use_ssl: bool, user: str, code: str, m: EmailMessage) -> None:
    # QQ accepts this EHLO identity, which skips the local hostname lookup outside
    # the socket timeout. TLS still verifies the configured server hostname.
    local_hostname = "[127.0.0.1]" if host.rstrip(".").lower() == "smtp.qq.com" else None
    context = ssl.create_default_context()
    if use_ssl:
        server = smtplib.SMTP_SSL(host, port, local_hostname=local_hostname,
                                  timeout=_SMTP_TIMEOUT_SEC, context=context)
    else:
        server = smtplib.SMTP(host, port, local_hostname=local_hostname, timeout=_SMTP_TIMEOUT_SEC)
    try:
        if not use_ssl:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
        server.login(user, code)
        server.send_message(m)
    finally:
        try:
            sock = getattr(server, "sock", None)
            if sock is not None and hasattr(sock, "settimeout"):
                sock.settimeout(2.0)
            server.quit()
        except Exception:
            if hasattr(server, "close"):
                try:
                    server.close()
                except Exception:
                    pass


def _send_email(cfg: dict, msg: dict) -> dict:
    """QQ 邮箱 SMTP：授权码不是登录密码；默认端口失败时立即在 587(STARTTLS)/465(SSL) 间切换并缓存健康端口 30 分钟。"""
    p = cfg.get("push", {})
    t0 = datetime.now()
    user = str(p.get("email_user") or "").strip()
    code = str(p.get("email_auth_code") or "").strip()
    to = str(p.get("email_to") or user).strip()
    host = str(p.get("email_smtp_host") or "smtp.qq.com").strip()
    try:
        port = int(p.get("email_smtp_port") or 587)
    except (TypeError, ValueError):
        port = 587
    ok, err = False, ""
    if not (user and code and to):
        err = "邮箱未配置完整"
    else:
        m = EmailMessage()
        m["Subject"] = msg.get("email_subject") or msg["title"]
        m["From"] = user
        m["To"] = to
        m["Date"] = formatdate(localtime=True)
        m.set_content(msg["text"])
        if msg.get("email_html"):
            m.add_alternative(str(msg["email_html"]), subtype="html")
        cached = _LAST_GOOD_SMTP.get(host)
        preferred = None
        if cached is not None and (time.monotonic() - cached[2]) < _SMTP_CACHE_TTL_SEC:
            preferred = (cached[0], cached[1])
        attempts = _email_attempts(port, preferred=preferred)
        for idx, (try_port, try_ssl) in enumerate(attempts):
            try:
                _send_email_once(host, try_port, try_ssl, user, code, m)
                _LAST_GOOD_SMTP[host] = (try_port, try_ssl, time.monotonic())
                if idx > 0:
                    logger.info("推送 QQ邮箱 在第 %d 次尝试（%s:%s）成功", idx + 1, host, try_port)
                ok, err = True, ""
                break
            except (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused) as exc:
                err = f"{type(exc).__name__}: {str(exc)[:80]}"
                break
            except Exception as exc:
                err = f"{type(exc).__name__}: {str(exc)[:80]}"
                if cached and (try_port, try_ssl) == (cached[0], cached[1]):
                    _LAST_GOOD_SMTP.pop(host, None)
                if idx + 1 < len(attempts):
                    time.sleep(0.25)
    if not ok:
        logger.warning("推送 QQ邮箱 失败: %s", err)
    return {"channel": NAMES["email"], "ok": ok, "error": err,
            "ms": int((datetime.now() - t0).total_seconds() * 1000)}


def send(cfg: dict, msg: dict, only: str | None = None) -> list[dict]:
    """发到已配置的通道（或只发 only 指定的那个）。返回每个通道的结果，失败不抛异常。"""
    _echo(f"\n==== {msg['title']} ====\n{msg['text']}\n")
    results = []
    for key, dest in targets(cfg).items():
        if only and key != only:
            continue
        if key == "email":
            results.append(_send_email(cfg, msg))
            continue
        t0 = datetime.now()
        try:
            if key == "feishu_webhook":
                r = requests.post(dest, json=msg["feishu"], timeout=8)
                ok = r.status_code == 200 and (r.json().get("code", r.json().get("StatusCode", 0)) == 0)
            elif key == "wecom_webhook":
                r = requests.post(dest, json={"msgtype": "markdown",
                                              "markdown": {"content": msg["text"].replace("\n", "\n> ")}}, timeout=8)
                ok = r.status_code == 200 and r.json().get("errcode", 0) == 0
            else:
                r = requests.post(f"https://sctapi.ftqq.com/{dest}.send", timeout=8,
                                  data={"title": msg["title"][:32], "desp": msg["text"].replace("\n", "\n\n")})
                ok = r.status_code == 200
            err = "" if ok else f"HTTP {r.status_code} {r.text[:80]}"
        except Exception as exc:
            ok, err = False, type(exc).__name__
        if not ok:
            logger.warning("推送 %s 失败: %s", NAMES[key], err)
        results.append({"channel": NAMES[key], "ok": ok, "error": err,
                        "ms": int((datetime.now() - t0).total_seconds() * 1000)})
    return results
