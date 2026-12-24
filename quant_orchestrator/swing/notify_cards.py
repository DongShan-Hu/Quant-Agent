"""QUANT·SWING 独立通知卡片（复用 watch.notify.send，不修改 watch 模块）。"""
from __future__ import annotations

import html as html_lib
from datetime import datetime
from typing import Any

from ..watch import notify as watch_notify
from . import storage, strategies

_ACCENTS = {
    "red": ("#D92D20", "#FEF3F2", "#FECDCA"),
    "green": ("#067647", "#ECFDF3", "#ABEFC6"),
    "blue": ("#1570EF", "#EFF8FF", "#B2DDFF"),
    "amber": ("#B54708", "#FFFAEB", "#FEDF89"),
}


def _h(v: Any) -> str:
    return html_lib.escape(str(v if v is not None else ""))


def _html_shell(title: str, tone: str, eyebrow: str, body_html: str) -> str:
    accent, _, _ = _ACCENTS.get(tone, _ACCENTS["blue"])
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        '<body style="margin:0;padding:0;background:#F5F5F7;color:#1D1D1F;'
        "font-family:-apple-system,BlinkMacSystemFont,'SF Pro Text','PingFang SC','Microsoft YaHei',sans-serif;\">"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F5F5F7;padding:18px 10px;">'
        '<tr><td align="center">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="max-width:620px;background:#FFFFFF;border-radius:16px;overflow:hidden;border:1px solid #E5E5EA;">'
        f'<tr><td style="height:5px;background:{accent};line-height:5px;font-size:0;">&nbsp;</td></tr>'
        '<tr><td style="padding:22px 24px 8px 24px;">'
        f'<div style="font-size:11px;font-weight:700;letter-spacing:1.1px;color:#6E6E73;">{_h(eyebrow)}</div>'
        f'<div style="font-size:21px;font-weight:700;line-height:1.35;margin-top:6px;color:#1D1D1F;">{_h(title)}</div>'
        '</td></tr>'
        f'<tr><td style="padding:8px 24px 22px 24px;">{body_html}</td></tr>'
        '<tr><td style="padding:14px 24px;background:#FBFBFD;border-top:1px solid #E5E5EA;font-size:12px;color:#6E6E73;">'
        'QUANT·SWING V2 独立AI波段工作台(:8766) · 仅作信号提醒与纪律辅助，绝不自动下单。'
        '</td></tr></table></td></tr></table></body></html>'
    )


def _feishu_card(title: str, text: str, template: str = "blue") -> dict:
    return {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": title[:60]}, "template": template},
            "elements": [{"tag": "markdown", "content": text}],
        },
    }


def _dispatch(cfg: dict, store: storage.SwingStore | None, kind: str, msg: dict, only: str | None = None) -> list[dict]:
    if not cfg.get("push_enabled", True) and not only:
        return []
    res = watch_notify.send(cfg, msg, only=only)
    if store is not None and res:
        store.log_push(kind, msg["title"], res)
    return res


def send_premarket_plan(
    cfg: dict,
    store: storage.SwingStore | None,
    regime: dict[str, Any],
    items: list[dict[str, Any]],
) -> list[dict]:
    """推送盘前/盘后 V2 选股预案卡片。"""
    state = str(regime.get("state") or "PASS")
    dt = str(regime.get("date") or datetime.now().strftime("%Y-%m-%d"))
    top = [it for it in items if it.get("ai_verdict") != "REJECT"][:8]
    tone = "red" if state == "ICE_PANIC" else ("amber" if state in ("REDUCE", "FREEZE") else "blue")
    title = f"【SWING 盘前预案 {dt}】周期:{state} · 精选 {len(top)} 只主板核心"

    lines = [
        f"市场周期：{state} | 主板涨{regime.get('up_cnt',0)}/跌{regime.get('down_cnt',0)} | 涨停{regime.get('lu_cnt',0)}/跌停{regime.get('ld_cnt',0)} | 昨涨停均{regime.get('plu_avg',0):+.2f}%",
        f"周期判定：{regime.get('summary','')}",
        "",
    ]
    rows_html = []
    for it in top:
        lbl = strategies.STRATEGY_LABELS.get(it["strategy"], it["strategy"])
        ai_txt = f"AI {it['ai_score']:.0f}({it['ai_verdict']})" if float(it.get("ai_score", -1)) >= 0 else "AI 待核"
        lines.append(
            f"- {it['code']} {it['name']} [{it.get('sector','')}] | {lbl} | 量{it['quant_score']:.0f} / {ai_txt} | 目标区 {it.get('target_zone','')}"
        )
        rows_html.append(
            '<tr style="border-bottom:1px solid #F0F0F5;">'
            f'<td style="padding:10px 4px;font-weight:600;">{_h(it["code"])} {_h(it["name"])}<br>'
            f'<span style="font-size:11px;color:#6E6E73;font-weight:400;">{_h(it.get("sector",""))} · {_h(lbl)}</span></td>'
            f'<td style="padding:10px 4px;text-align:right;font-weight:700;">量{_h(it["quant_score"])}<br>'
            f'<span style="font-size:11px;color:#1570EF;">{_h(ai_txt)}</span></td>'
            f'<td style="padding:10px 4px;text-align:right;font-size:12px;">{_h(it.get("target_zone",""))}</td>'
            '</tr>'
        )
    accent, tint, border = _ACCENTS[tone]
    body_html = (
        f'<div style="background:{tint};border:1px solid {border};border-radius:12px;padding:12px 14px;margin-bottom:14px;">'
        f'<div style="font-size:13px;font-weight:700;color:{accent};">周期门禁：{state}（涨停{regime.get("lu_cnt",0)} / 跌停{regime.get("ld_cnt",0)} / 昨涨停{regime.get("plu_avg",0):+.2f}%）</div>'
        f'<div style="font-size:13px;color:#3A3A3C;margin-top:4px;line-height:1.6;">{_h(regime.get("summary",""))}</div>'
        '</div>'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:13px;">'
        + ("".join(rows_html) if rows_html else '<tr><td style="padding:12px;color:#6E6E73;">当日无通过弹性门槛的候选股，保持空仓等待。</td></tr>')
        + '</table>'
    )
    msg = {
        "title": title,
        "text": "\n".join(lines),
        "email_subject": title,
        "email_html": _html_shell(title, tone, "QUANT·SWING V2 / 盘前慢思考预案", body_html),
        "feishu": _feishu_card(title, "\n".join(lines), template="red" if state == "ICE_PANIC" else "blue"),
    }
    return _dispatch(cfg, store, "PREMARKET", msg)


def send_entry_signal(cfg: dict, store: storage.SwingStore | None, sig: dict[str, Any]) -> list[dict]:
    """推送盘中 V2 微结构买点触发卡片。"""
    title = f"【SWING 买点】{sig['code']} {sig['name']} {sig['trigger_px']:.2f} ({sig['trigger_chg']:+.2f}%)"
    ai_sc = float(sig.get("ai_score", -1))
    ai_lbl = f"{sig.get('ai_action','')} ({ai_sc:.0f})" if ai_sc >= 0 else f"{sig.get('ai_action','规则放行')}(未打分)"
    lines = [
        f"策略：{strategies.STRATEGY_LABELS.get(sig['strategy'], sig['strategy'])}",
        f"触发价：{sig['trigger_px']:.2f}（{sig['trigger_chg']:+.2f}%）| 均价 VWAP：{sig.get('vwap',0):.2f}",
        f"V2微结构：主动买占比 {sig.get('active_buy_ratio',0)*100:.0f}% | 封单递减 {sig.get('seal_decay_rate',0)*100:.0f}%",
        f"板块锚点：{sig.get('anchor_status','')}",
        f"建议仓位：{sig.get('suggested_lots',0)}股（约¥{sig.get('suggested_amt',0):,.0f}）",
        f"触发理由：{sig.get('trigger_reason','')}",
        f"AI复核：{ai_lbl} {sig.get('ai_note','')}",
    ]
    accent, tint, border = _ACCENTS["red"]
    body_html = (
        f'<div style="background:{tint};border:1px solid {border};border-radius:12px;padding:14px 16px;">'
        f'<div style="font-size:12px;font-weight:700;color:{accent};">{_h(strategies.STRATEGY_LABELS.get(sig["strategy"], sig["strategy"]))}</div>'
        f'<div style="font-size:28px;font-weight:700;margin-top:6px;">¥{sig["trigger_px"]:.2f} '
        f'<span style="font-size:15px;color:{accent};">({sig["trigger_chg"]:+.2f}%)</span></div>'
        f'<div style="font-size:13px;color:#3A3A3C;margin-top:6px;">主动买 {sig.get("active_buy_ratio",0)*100:.0f}% · 封单递减 {sig.get("seal_decay_rate",0)*100:.0f}% · 建议 {sig.get("suggested_lots",0)}股 (¥{sig.get("suggested_amt",0):,.0f})</div>'
        '</div>'
        f'<div style="margin-top:12px;font-size:13px;line-height:1.7;color:#1D1D1F;">'
        f'<b>触发理由：</b>{_h(sig.get("trigger_reason",""))}<br>'
        f'<b>板块锚点：</b>{_h(sig.get("anchor_status",""))}<br>'
        f'<b>AI 复核：</b>{_h(sig.get("ai_action",""))} · {_h(sig.get("ai_note",""))}'
        '</div>'
    )
    msg = {
        "title": title,
        "text": "\n".join(lines),
        "email_subject": title,
        "email_html": _html_shell(title, "red", "QUANT·SWING V2 / 盘中低吸与反核触发", body_html),
        "feishu": _feishu_card(title, "\n".join(lines), template="red"),
    }
    return _dispatch(cfg, store, "ENTRY", msg)


def send_exit_alert(cfg: dict, store: storage.SwingStore | None, alert: dict[str, Any]) -> list[dict]:
    """推送盘中 0 延迟止盈/止损/T+1 纪律提醒卡片。"""
    is_stop = "STOP" in str(alert.get("direction", ""))
    tone = "green" if is_stop else "amber"
    tag = "硬止损" if is_stop else "止盈/纪律出场"
    title = f"【SWING {tag}】{alert['code']} {alert['name']} {alert['trigger_px']:.2f} (浮盈{alert.get('pnl_pct',0):+.2f}%)"
    lines = [
        f"建议动作：{alert.get('action_ratio','')} | 持仓周期：T+{alert.get('hold_days',0)}",
        f"现价：{alert['trigger_px']:.2f}（日内{alert.get('trigger_chg',0):+.2f}%）| 持仓浮盈：{alert.get('pnl_pct',0):+.2f}%",
        f"主动买占比：{alert.get('active_buy_ratio',0)*100:.0f}% | VWAP：{alert.get('vwap',0):.2f}",
        f"纪律依据：{alert.get('trigger_reason','')}",
    ]
    accent, tint, border = _ACCENTS[tone]
    body_html = (
        f'<div style="background:{tint};border:1px solid {border};border-radius:12px;padding:14px 16px;">'
        f'<div style="font-size:12px;font-weight:700;color:{accent};">{_h(tag)} · {_h(alert.get("action_ratio",""))}</div>'
        f'<div style="font-size:26px;font-weight:700;margin-top:6px;">¥{alert["trigger_px"]:.2f} '
        f'<span style="font-size:15px;color:{accent};">持仓 {alert.get("pnl_pct",0):+.2f}%</span></div>'
        f'<div style="font-size:13px;color:#3A3A3C;margin-top:8px;line-height:1.65;">{_h(alert.get("trigger_reason",""))}</div>'
        '</div>'
    )
    msg = {
        "title": title,
        "text": "\n".join(lines),
        "email_subject": title,
        "email_html": _html_shell(title, tone, "QUANT·SWING V2 / 0延迟出场风控", body_html),
        "feishu": _feishu_card(title, "\n".join(lines), template="green" if is_stop else "orange"),
    }
    return _dispatch(cfg, store, "EXIT", msg)


def send_test_card(cfg: dict, store: storage.SwingStore | None, only: str | None = None) -> list[dict]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    title = f"【SWING 测试】QUANT·SWING V2 通道连通验证 ({now})"
    text = f"测试时间：{now}\n服务端口：http://127.0.0.1:{cfg.get('server_port', 8766)}\n状态：通道配置正常，不会自动下单。"
    body_html = f'<div style="font-size:14px;line-height:1.7;">测试时间：<b>{_h(now)}</b><br>工作台地址：<code>http://127.0.0.1:{cfg.get("server_port", 8766)}</code><br>通道正常！</div>'
    msg = {
        "title": title,
        "text": text,
        "email_subject": title,
        "email_html": _html_shell(title, "blue", "QUANT·SWING V2 / 推送连通性测试", body_html),
        "feishu": _feishu_card(title, text, template="blue"),
    }
    return _dispatch(cfg, store, "TEST", msg, only=only)
