"""模型稳健性检验 —— 决定那个 +42% 年化能不能信.

一次漂亮的回测说明不了任何事。真正要问的是：这个超额收益是**一直存在**，
还是靠某一段行情、某一个参数、某一个成本假设撑起来的？

三道检验，任何一道崩了就别上实盘：
  1. 分段稳定性 —— 把样本外切成 4 段，看超额收益是否每段都在。
     只在某一段爆发 = 撞上了一波行情，不是 alpha。
  2. topk 敏感度 —— 持仓 20/30/50/100 只。alpha 只在 topk=30 存在 = 参数挖出来的。
  3. 成本敏感度 —— 手续费 ×1/×2/×3。日均换手 20% 的策略，成本翻倍就死属于正常，
     但要知道死在哪。

复用已训练好的预测（pred_test.pkl），不重新训练，所以很快。

用法:
    py -3.12 -m quant_orchestrator.research.robustness --qlib-dir <数据目录>
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from ..log import get_logger
from . import alpha_model as am

logger = get_logger(__name__)


def _row(name: str, bt: dict) -> dict:
    if not bt or "error" in bt:
        return {"名称": name, "错误": (bt or {}).get("error", "未运行")}
    return {
        "名称": name,
        "累计": bt["cum_return"],
        "年化": bt["annual_return"],
        "夏普": bt["sharpe"],
        "最大回撤": bt["max_drawdown"],
        "超额年化": bt["excess_annual_return"],
        "超额IR": bt["excess_ir"],
        "基准累计": bt["bench_cum_return"],
    }


def subperiods(pred: pd.DataFrame, topk: int, n_drop: int, n: int = 4) -> list[dict]:
    """把样本外等分成 n 段分别回测。alpha 应该每段都在，不是只在某一段。"""
    dates = pred.index.get_level_values("datetime").unique().sort_values()
    chunks = [dates[i * len(dates) // n:(i + 1) * len(dates) // n] for i in range(n)]
    out = []
    for i, ch in enumerate(chunks, 1):
        if len(ch) < 20:
            continue
        s, e = str(ch[0].date()), str(ch[-1].date())
        logger.info("分段 %d/%d: %s → %s (%d 天)", i, n, s, e, len(ch))
        bt = am.run_backtest(pred, topk, n_drop, start=s, end=e)
        out.append(_row(f"第{i}段 {s[2:]}~{e[2:]}", bt))
    return out


def topk_sweep(pred: pd.DataFrame, n_drop: int, ks=(20, 30, 50, 100)) -> list[dict]:
    out = []
    for k in ks:
        logger.info("topk=%d", k)
        out.append(_row(f"topk={k}", am.run_backtest(pred, k, n_drop)))
    return out


def cost_sweep(pred: pd.DataFrame, topk: int, n_drop: int, mults=(1, 2, 3)) -> list[dict]:
    out = []
    for m in mults:
        ex = dict(am.EXCHANGE_KWARGS)
        ex["open_cost"] = am.EXCHANGE_KWARGS["open_cost"] * m
        ex["close_cost"] = am.EXCHANGE_KWARGS["close_cost"] * m
        logger.info("成本 ×%d (买%.2f%% 卖%.2f%%)", m, ex["open_cost"] * 100, ex["close_cost"] * 100)
        out.append(_row(f"成本×{m}", am.run_backtest(pred, topk, n_drop, exchange_kwargs=ex)))
    return out


def print_table(title: str, rows: list[dict]) -> None:
    print(f"\n【{title}】")
    if not rows:
        print("  （无结果）")
        return
    hdr = f"{'':<20}{'累计':>10}{'年化':>10}{'夏普':>8}{'最大回撤':>11}{'超额年化':>11}{'超额IR':>9}{'基准':>10}"
    print(hdr)
    for r in rows:
        if "错误" in r:
            print(f"{r['名称']:<20}  {r['错误']}")
            continue
        print(f"{r['名称']:<20}{r['累计']:>+10.2%}{r['年化']:>+10.2%}{r['夏普']:>8.2f}"
              f"{r['最大回撤']:>+11.2%}{r['超额年化']:>+11.2%}{r['超额IR']:>9.2f}"
              f"{(r['基准累计'] or 0):>+10.2%}")


def verdict(sub: list[dict], tk: list[dict], cost: list[dict]) -> list[str]:
    """把三道检验压成几句人话结论。"""
    notes = []
    ok_sub = [r for r in sub if "错误" not in r]
    if ok_sub:
        pos = sum(1 for r in ok_sub if r["超额年化"] > 0)
        notes.append(
            f"分段稳定性: {pos}/{len(ok_sub)} 段超额为正。"
            + ("每段都正，稳定性通过。" if pos == len(ok_sub)
               else "存在负超额分段，说明收益不是均匀产生的，实盘会有长时间难受期。")
        )
    ok_tk = [r for r in tk if "错误" not in r]
    if ok_tk:
        pos = sum(1 for r in ok_tk if r["超额年化"] > 0)
        spread = max(r["超额年化"] for r in ok_tk) - min(r["超额年化"] for r in ok_tk)
        notes.append(
            f"topk 敏感度: {pos}/{len(ok_tk)} 个取值超额为正，最好与最差相差 {spread:.1%}。"
            + ("对参数不敏感，不像挖出来的。" if pos == len(ok_tk)
               else "部分取值失效，参数依赖偏强。")
        )
    ok_c = [r for r in cost if "错误" not in r]
    if ok_c:
        alive = [r["名称"] for r in ok_c if r["超额年化"] > 0]
        notes.append(
            f"成本敏感度: 超额为正的档位 = {', '.join(alive) if alive else '无'}。"
            + ("成本翻三倍仍活，说明不是靠低成本假设。" if len(alive) == len(ok_c)
               else "成本上升后失效，实盘滑点必须严格控制。")
        )
    return notes


def main() -> int:
    ap = argparse.ArgumentParser(description="Alpha 模型稳健性检验")
    ap.add_argument("--qlib-dir", type=Path, default=am.DEFAULT_QLIB_DIR)
    ap.add_argument("--pred", type=Path, default=am.ARTIFACT_DIR / "pred_test.pkl")
    ap.add_argument("--topk", type=int, default=30)
    ap.add_argument("--n-drop", type=int, default=3)
    ap.add_argument("--out", type=Path, default=am.ARTIFACT_DIR / "robustness.json")
    args = ap.parse_args()

    if not args.pred.exists():
        raise SystemExit(f"找不到预测文件 {args.pred}，先跑 alpha_model")

    am.init_qlib(args.qlib_dir)
    pred = pd.read_pickle(args.pred)
    logger.info("载入预测 %d 行", len(pred))

    sub = subperiods(pred, args.topk, args.n_drop)
    tk = topk_sweep(pred, args.n_drop)
    cost = cost_sweep(pred, args.topk, args.n_drop)

    print("\n" + "=" * 90)
    print(f"稳健性检验  样本外 {am.SEGMENTS['test'][0]} → {am.SEGMENTS['test'][1]}  基准 {am.BENCHMARK}")
    print("=" * 90)
    print_table("分段稳定性（默认 topk/成本）", sub)
    print_table("topk 敏感度（全区间）", tk)
    print_table("成本敏感度（全区间）", cost)

    print("\n【结论】")
    notes = verdict(sub, tk, cost)
    for n in notes:
        print(f"  · {n}")
    print()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(
        {"subperiods": sub, "topk_sweep": tk, "cost_sweep": cost, "verdict": notes},
        ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"已存: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
