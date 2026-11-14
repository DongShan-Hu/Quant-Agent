"""实时AI影子运行报告：数量、延迟、有效性与后续路径，不混入原规则胜率。"""
from __future__ import annotations

from datetime import datetime

from . import live_journal, replay, settings


_REPORT_CACHE: dict[tuple, str] = {}


def text(db, date: str | None = None, cfg: dict | None = None) -> str:
    date = date or datetime.now().strftime("%Y-%m-%d")
    metrics = live_journal.report_metrics(db, date)
    s = metrics["stats"]
    n = int(s.get("n") or 0)
    if not n:
        return f"{date} 实时AI影子没有记录。"
    cache_key = (id(db), date, n, int(s.get("max_id") or 0),
                 int(s.get("eligible_candidates") or 0), int(s.get("fwd_n") or 0),
                 int(s.get("fwd_close_n") or 0))
    if cache_key in _REPORT_CACHE:
        return _REPORT_CACHE[cache_key]

    tokens = int(s.get("total_tokens") or 0)
    current_n = int(s.get("current_n") or 0)
    queue_note = f"模型返回 {n} 次，返回时仍有效 {current_n} 次，过期 {n - current_n} 次"
    lines = [f"{date} 实时AI主判影子小结（不推送、不下单）", queue_note,
             f"候选 {int(s.get('candidates') or 0)} 次，其中返回时有效 {int(s.get('eligible_candidates') or 0)} 次；错误 {int(s.get('errors') or 0)} 次",
             f"平均延迟 {float(s.get('avg_ms') or 0):.0f}ms，最大 {int(s.get('max_ms') or 0)}ms；记录总token {tokens:,}"]
    ev = replay.evaluate_shadow_outcomes(metrics["candidates"], cfg or settings.load())
    if ev["graded_episodes"]:
        lines.append(
            f"去重可执行波次（5分钟冷却）{ev['graded_episodes']}/{ev['episodes']} 个（同日正倒T切换 {ev['flips']} 次）："
            f"止盈 {ev['tp']} 止损 {ev['sl']}，扣费净胜 {ev['wins']} 次（{ev['win_rate']:.0%}），"
            f"单次净均益 {ev['avg_net']:+.2%}，合计 {ev['sum_net']:+.2%}"
        )
    fwd_close_n = int(s.get("fwd_close_n") or 0)
    if fwd_close_n:
        c_avg = float(s.get("fwd_close_avg") or 0.0)
        c_pos = int(s.get("fwd_close_pos") or 0)
        lines.append(f"无偏评估：15分钟到期收盘方向 {fwd_close_n} 条，顺向 {c_pos} 条（{c_pos/fwd_close_n:.0%}），均值 {c_avg:+.2f}%")
    fwd_n = int(s.get("fwd_n") or 0)
    if fwd_n:
        avg = float(s.get("fwd_avg") or 0.0)
        positive = int(s.get("fwd_pos") or 0)
        lines.append(f"参考极值：15分钟最大有利波动MFE(未扣费/非收盘) {fwd_n} 条，有利 {positive} 条，均值 {avg:+.2f}%")
    elif not ev["graded_episodes"] and not fwd_close_n:
        lines.append("尚无完整收盘分时评价；收盘补齐分时库后运行 replay grade。")
    out = "\n".join(lines)
    _REPORT_CACHE[cache_key] = out
    return out


if __name__ == "__main__":
    from . import journal
    print(text(journal.conn()))
