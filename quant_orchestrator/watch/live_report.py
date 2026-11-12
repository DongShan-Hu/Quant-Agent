"""实时AI影子运行报告：数量、延迟、有效性与后续路径，不混入原规则胜率。"""
from __future__ import annotations

import json
from datetime import datetime

from . import live_journal


def text(db, date: str | None = None) -> str:
    date = date or datetime.now().strftime("%Y-%m-%d")
    rows = live_journal.judgements_on(db, date, limit=100000)
    rows = list(reversed(rows))
    rows = [r for r in rows if r.get("source", "live") == "live"]
    s = live_journal.summary(db, date)
    if not rows:
        return f"{date} 实时AI影子没有记录。"
    tokens = sum((r.get("tokens_json") or {}).get("total_tokens", 0) for r in rows if isinstance(r.get("tokens_json"), dict))
    queue_note = f"模型返回 {s['n']} 次，返回时仍有效 {s['current_n'] or 0} 次，过期 {s['n'] - (s['current_n'] or 0)} 次"
    lines = [f"{date} 实时AI主判影子小结（不推送、不下单）", queue_note,
             f"候选 {s['candidates'] or 0} 次，其中返回时有效 {s['eligible_candidates'] or 0} 次；错误 {s['errors'] or 0} 次",
             f"平均延迟 {s['avg_ms'] or 0:.0f}ms，最大 {s['max_ms'] or 0}ms；记录总token {tokens:,}"]
    graded = [r for r in rows if r.get("fwd_15m_favorable_pct") is not None and r["direction"] in ("BUY_T", "SELL_T")]
    if graded:
        avg = sum(r["fwd_15m_favorable_pct"] for r in graded) / len(graded)
        positive = sum(r["fwd_15m_favorable_pct"] > 0 for r in graded)
        lines.append(f"后续15分钟方向评价 {len(graded)} 条，方向有利 {positive} 条，平均最有利空间 {avg:+.2f}%"
                     "（分钟线近似、未扣成本，不是可成交回测）")
    else:
        lines.append("尚无完整15分钟路径评价；收盘补齐分时库后运行 replay grade。")
    return "\n".join(lines)


if __name__ == "__main__":
    from . import journal
    print(text(journal.conn()))
