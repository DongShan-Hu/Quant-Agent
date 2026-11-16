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
from datetime import datetime
from email.message import EmailMessage

import requests

from ..log import get_logger

logger = get_logger(__name__)

_ENV = {"feishu_webhook": "QO_PUSH_FEISHU_WEBHOOK", "wecom_webhook": "QO_PUSH_WECOM_WEBHOOK",
        "serverchan_key": "QO_PUSH_SERVERCHAN_KEY"}
NAMES = {"feishu_webhook": "飞书", "wecom_webhook": "企业微信", "serverchan_key": "Server酱",
         "email": "QQ邮箱"}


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
        fields.append(("建议做T股数", f"{int(sig['shares'])} 股（约 ¥{amt:,.0f}）"))
    if sig.get("cost_pct") is not None:
        basis = (f"按 ¥{sig['notional']:,.0f} 名义金额" if sig.get("notional")
                 else "按默认 2 万元名义金额")
        fields.append(("估算往返成本", f"{sig['cost_pct']:.2%}（{basis}，含佣金/印花税/滑点）"))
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
    return {"title": title, "text": "\n".join(text_lines), "feishu": card}


def plain_message(title: str, text: str, color: str = "blue") -> dict:
    card = {"msg_type": "interactive", "card": {
        "header": {"template": color, "title": {"tag": "plain_text", "content": title}},
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": text}}]}}
    return {"title": title, "text": f"{title}\n{text}", "feishu": card}


def rule_warn_message(sig: dict) -> dict:
    """方案 A+B 双轨：量化硬规则已命中，AI 低分或发生微幅漂移/跨分钟复核时的预警卡片（保留人工确认权）。"""
    buy = sig["side"] == "BUY_T"
    ai_ok = bool(sig.get("ai_approved"))
    if ai_ok:
        title = f"⚠️ [{'正T低吸' if buy else '倒T高抛'}规则触发 · AI {sig['score']}分待复核] {sig['name']} ({sig['code']}) ¥{sig['price']:.2f}"
    else:
        title = f"⚠️ [{'正T低吸' if buy else '倒T高抛'}规则触发 · AI预警 {sig['score']}分] {sig['name']} ({sig['code']}) ¥{sig['price']:.2f}"
    fields = [
        ("触发算子", sig["op"]),
        ("当前触发价", f"¥{sig['price']:.2f}"),
        ("默认止盈价", f"¥{sig['target']:.2f}"),
        ("默认止损价", f"¥{sig['stop']:.2f}"),
        ("AI 预警评分", f"{sig['score']} / 100"),
        ("分时均线偏离", f"{sig['dev']:+.2%}"),
    ]
    if sig.get("shares"):
        amt = float(sig.get("notional") or (float(sig["price"]) * int(sig["shares"])))
        fields.append(("建议做T股数", f"{int(sig['shares'])} 股（约 ¥{amt:,.0f}）"))
    if ai_ok:
        note_txt = (
            f"复核原因：{sig.get('soft_reason') or '价格小幅漂移或跨分钟波动'}\n"
            f"AI 判词：{sig.get('reason') or '--'}\n"
            f"规则与 AI 均认可方向，但触发了追价/时效复核拦截；如仍认可当前价位，可在工作台点击【仍按规则确认】建仓"
            f"（参考有效截止 {sig['valid_until']}）。"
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
    return {"title": title, "text": "\n".join(text_lines), "feishu": card}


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


def _email_attempts(port: int) -> list[tuple[int, bool]]:
    """构造 SMTP 发送尝试顺序：首选配置端口，瞬时失败后重试一次并自动备选 465/587。"""
    use_ssl = (port == 465)
    attempts = [(port, use_ssl), (port, use_ssl)]
    if port == 587:
        attempts.append((465, True))
    elif port == 465:
        attempts.append((587, False))
    return attempts


def _send_email_once(host: str, port: int, use_ssl: bool, user: str, code: str, m: EmailMessage) -> None:
    if use_ssl:
        server = smtplib.SMTP_SSL(host, port, timeout=10, context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(host, port, timeout=10)
        server.ehlo()
        server.starttls(context=ssl.create_default_context())
        server.ehlo()
    try:
        server.login(user, code)
        server.send_message(m)
    finally:
        try:
            server.quit()
        except Exception:
            if hasattr(server, "close"):
                try:
                    server.close()
                except Exception:
                    pass


def _send_email(cfg: dict, msg: dict) -> dict:
    """QQ 邮箱 SMTP：授权码不是登录密码；默认端口失败时自动重试并在 465(SSL)/587(STARTTLS) 间切换兜底。"""
    p = cfg.get("push", {})
    t0 = datetime.now()
    user = str(p.get("email_user") or "").strip()
    code = str(p.get("email_auth_code") or "").strip()
    to = str(p.get("email_to") or user).strip()
    host = str(p.get("email_smtp_host") or "smtp.qq.com").strip()
    try:
        port = int(p.get("email_smtp_port") or 465)
    except (TypeError, ValueError):
        port = 465
    ok, err = False, ""
    if not (user and code and to):
        err = "邮箱未配置完整"
    else:
        m = EmailMessage()
        m["Subject"] = msg["title"]
        m["From"] = user
        m["To"] = to
        m.set_content(msg["text"])
        attempts = _email_attempts(port)
        for idx, (try_port, try_ssl) in enumerate(attempts):
            try:
                _send_email_once(host, try_port, try_ssl, user, code, m)
                if idx > 0:
                    logger.info("推送 QQ邮箱 在第 %d 次尝试（%s:%s）成功", idx + 1, host, try_port)
                ok, err = True, ""
                break
            except (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused) as exc:
                err = f"{type(exc).__name__}: {str(exc)[:80]}"
                break
            except Exception as exc:
                err = f"{type(exc).__name__}: {str(exc)[:80]}"
                if idx + 1 < len(attempts):
                    time.sleep(0.4)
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
