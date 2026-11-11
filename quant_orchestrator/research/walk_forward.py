"""Walk-forward 滚动重训 —— 回答一个问题：最近半年的负超额，是模型过期还是因子失效？

背景：单次训练的模型（数据截至 2023-06）在样本外前三段表现很好，第四段
（2026-01~2026-08）超额 -7.54%。两种解释后果完全不同：

  · **模型过期** —— 定期重训就能修好，策略可用。
  · **因子失效** —— Alpha158 这套量价因子在当前市场不work了，重训也没用，别上实盘。

做法：每半年重训一次，每折的模型**只看它测试窗口之前的数据**，然后把四折的
样本外预测拼成一条连续序列。如果第四折重训后转正 → 模型过期；仍然负 → 因子失效。

关键细节：
  · 训练窗口是扩张式的（一直从 2018 开始），符合实盘"数据越攒越多"的现实。
  · valid 段结束到 test 段开始之间留了两周以上的隔离带。标签是
    `Ref($close,-2)/Ref($close,-1)-1`，会往后看 2 天，贴着切会泄漏。
  · 归一化统计量（fit_start/fit_end）只在训练段上拟合，不碰测试段。

用法:
    py -3.12 -m quant_orchestrator.research.walk_forward --qlib-dir <数据目录>
"""

from __future__ import annotations

import argparse
import gc
import json
from pathlib import Path

import pandas as pd

from ..log import get_logger
from . import alpha_model as am

logger = get_logger(__name__)

# (折名, train_start, train_end, valid_start, valid_end, test_start, test_end)
# 测试窗口刻意对齐 robustness.py 里的四个分段，方便和单次训练直接对比。
FOLDS = [
    ("F1", "2018-01-01", "2023-12-14", "2023-12-15", "2024-06-14", "2024-07-01", "2025-01-03"),
    ("F2", "2018-01-01", "2024-06-14", "2024-06-15", "2024-12-15", "2025-01-06", "2025-07-17"),
    ("F3", "2018-01-01", "2024-12-15", "2024-12-16", "2025-06-30", "2025-07-18", "2026-01-22"),
    ("F4", "2018-01-01", "2025-06-30", "2025-07-01", "2026-01-05", "2026-01-23", "2026-08-05"),
]


def fold_universe(qlib_dir, train_start: str, train_end: str,
                  top_n: int = 2500, min_bars: int = 500) -> list[str]:
    """按**训练段**的流动性排名取前 top_n 只。

    两个作用：
      1. 控内存 —— 全市场 4830 只 × 2087 天 × 157 特征，qlib 同时持有
         raw/infer/learn 三份约 29GB，逼近上限；2500 只降到约 15GB。
      2. 只买买得到的 —— 成交额垫底的票滑点能吃掉全部 alpha。

    排名只用训练段数据，测试段完全没参与，所以不是未来函数。
    """
    from qlib.data import D

    pool = am.stock_universe(qlib_dir, min_bars=min_bars)
    if len(pool) <= top_n:
        return pool
    df = D.features(pool, ["$close * $volume"], start_time=train_start, end_time=train_end)
    if df is None or df.empty:
        logger.warning("取不到成交额，退回按历史长度取前 %d 只", top_n)
        return pool[:top_n]
    # 用中位数而不是均值：个别天的天量不该把长期不活跃的票抬进来
    med = df.iloc[:, 0].groupby(level="instrument").median().dropna()
    keep = med.nlargest(top_n).index.tolist()
    logger.info("流动性选池(训练段 %s~%s): %d → %d 只", train_start, train_end, len(pool), len(keep))
    return keep


def _embargo_valid_end(valid_end: str, test_start: str, horizon: int) -> str:
    """把 valid 段末尾往前挪，保证它的标签看不到测试段。

    标签往后看 horizon+1 个交易日。折次配置里的隔离带（17~22 自然日 ≈ 12~15 个
    交易日）对 1 日标签够用，对 10 日标签就会泄漏 —— 必须按 horizon 收窄。
    """
    from qlib.data import D

    need = horizon + 2                       # 多留一天缓冲
    cal = [d for d in D.calendar(start_time=valid_end, end_time=test_start)]
    if len(cal) <= need:
        return valid_end
    cal_before = D.calendar(end_time=valid_end)
    if len(cal_before) <= need:
        return valid_end
    return str(cal_before[-need].date())


def run_fold(fold, instruments: list[str], label_horizon: int = 1) -> tuple[pd.DataFrame, dict]:
    """训一折，返回该折的样本外预测和 IC 指标。"""
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data.dataset import DatasetH

    name, tr_s, tr_e, va_s, va_e, te_s, te_e = fold
    if label_horizon > 1:
        va_e = _embargo_valid_end(va_e, te_s, label_horizon)
    logger.info("[%s] train %s~%s | valid %s~%s | test %s~%s | 标签%d日",
                name, tr_s, tr_e, va_s, va_e, te_s, te_e, label_horizon)

    handler = am.build_handler(instruments, start=tr_s, end=te_e,
                               fit_start=tr_s, fit_end=tr_e,
                               label_horizon=label_horizon)
    dataset = DatasetH(handler=handler, segments={
        "train": [tr_s, tr_e], "valid": [va_s, va_e], "test": [te_s, te_e]})

    model = LGBModel(**am.LGB_PARAMS)
    model.fit(dataset)

    pred = model.predict(dataset, segment="test")
    if isinstance(pred, pd.Series):
        pred = pred.to_frame("score")
    pred.columns = ["score"]

    ic = am.signal_metrics(pred, dataset)
    logger.info("[%s] 样本外 %d 行  IC %s  RankIC %s",
                name, len(pred), ic.get("ic"), ic.get("rank_ic"))

    del dataset, handler, model
    gc.collect()
    return pred, ic


def verdict(rows: list[dict]) -> list[str]:
    """把各折结果压成结论。

    关键：**必须同时看 IC 和收益**，只看收益会得出错误结论。
      · IC 塌向 0 且收益转负  → 因子真的失效了，重训救不了。
      · IC 保持甚至走高、收益却转负 → 信号没坏，坏在**从打分到组合的那一步**：
        TopkDropout 无约束选前 30 只，会带上行业和风格的裸敞口，
        这些敞口一反向就能盖过选股 alpha。这时该补风险模型，不是换因子。
    """
    ok = [r for r in rows if "错误" not in r]
    if not ok:
        return ["所有折都失败"]

    out = []
    pos = sum(1 for r in ok if r["超额年化"] > 0)
    ics = [r["RankIC"] for r in ok if r.get("RankIC") is not None]
    out.append(f"滚动重训后 {pos}/{len(ok)} 折超额为正；"
               f"各折 RankIC {', '.join(f'{v:+.4f}' for v in ics)}")

    last = ok[-1]
    if last["超额年化"] <= 0 and last.get("RankIC") is not None:
        ic_rank = sorted(ics)
        ic_is_top = last["RankIC"] >= ic_rank[-1] - 1e-9
        if last["RankIC"] <= 0:
            out.append(f"最后一折 RankIC {last['RankIC']:+.4f} 已转负 → **因子失效**，重训救不了。")
        elif ic_is_top:
            out.append(
                f"最后一折 RankIC {last['RankIC']:+.4f} 是各折最高，收益却 "
                f"{last['超额年化']:+.2%} → **不是因子失效，也不是模型过期**。"
                f"预测力还在，亏在组合构建：TopkDropout 无约束持仓带的行业/风格裸敞口。"
                f"下一步该补风险模型（行业中性+单票上限+换手上限），不是换因子。")
        else:
            out.append(f"最后一折 RankIC {last['RankIC']:+.4f} 仍为正但收益 "
                       f"{last['超额年化']:+.2%} → 信号尚可，问题更可能在组合构建或市场环境。")

    # 收益是否被单一窗口绑架
    exc = [r["超额年化"] for r in ok]
    best = max(exc)
    rest = [e for e in exc if e != best]
    if rest and best > 2 * max(abs(min(rest)), abs(sum(rest) / len(rest)), 1e-9):
        out.append(f"超额高度集中在单一窗口（最好一折 {best:+.2%}，其余各折均值 "
                   f"{sum(rest)/len(rest):+.2%}）→ 整体收益被一段行情绑架，稳健性存疑。")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Walk-forward 滚动重训")
    ap.add_argument("--qlib-dir", type=Path, default=am.DEFAULT_QLIB_DIR)
    ap.add_argument("--topk", type=int, default=30)
    ap.add_argument("--n-drop", type=int, default=3)
    ap.add_argument("--top-n", type=int, default=2500, help="每折按训练段流动性取前N只")
    ap.add_argument("--min-bars", type=int, default=500)
    ap.add_argument("--label-horizon", type=int, default=1,
                    help="标签前瞻天数。1=默认(高换手)，5/10 可显著降低换手")
    ap.add_argument("--out", type=Path, default=am.ARTIFACT_DIR / "walk_forward.json")
    args = ap.parse_args()

    am.init_qlib(args.qlib_dir)

    preds, rows = [], []
    for fold in FOLDS:
        name, tr_s, tr_e, *_, te_s, te_e = fold
        try:
            # 每折用自己训练段的流动性重新选池，测试段不参与排名
            instruments = fold_universe(args.qlib_dir, tr_s, tr_e,
                                        top_n=args.top_n, min_bars=args.min_bars)
            pred, ic = run_fold(fold, instruments, label_horizon=args.label_horizon)
        except Exception as exc:
            logger.error("[%s] 训练失败: %s: %s", name, type(exc).__name__, exc)
            rows.append({"折": name, "区间": f"{te_s[2:]}~{te_e[2:]}", "错误": str(exc)[:80]})
            continue
        preds.append(pred)
        bt = am.run_backtest(pred, args.topk, args.n_drop, start=te_s, end=te_e)
        rows.append({
            "折": name, "区间": f"{te_s[2:]}~{te_e[2:]}",
            "训练截止": fold[2],
            "universe": len(instruments),
            "IC": ic.get("ic"), "RankIC": ic.get("rank_ic"),
            "累计": bt.get("cum_return"), "年化": bt.get("annual_return"),
            "夏普": bt.get("sharpe"), "最大回撤": bt.get("max_drawdown"),
            "超额年化": bt.get("excess_annual_return"), "超额IR": bt.get("excess_ir"),
        })

    if not preds:
        raise SystemExit("所有折都失败了")

    combined = pd.concat(preds).sort_index()
    logger.info("拼接后样本外预测 %d 行", len(combined))
    overall = am.run_backtest(combined, args.topk, args.n_drop,
                              start=FOLDS[0][5], end=FOLDS[-1][6])

    # ---------------- report ---------------- #
    print("\n" + "=" * 104)
    print(f"Walk-forward 滚动重训（每半年重训，扩张窗口）  topk={args.topk} n_drop={args.n_drop}")
    print("=" * 104)
    print(f"{'折':<4}{'测试区间':<16}{'训练截止':<12}{'IC':>8}{'RankIC':>9}"
          f"{'累计':>10}{'年化':>10}{'夏普':>8}{'最大回撤':>11}{'超额年化':>11}{'超额IR':>9}")
    for r in rows:
        if "错误" in r:
            print(f"{r['折']:<4}{r['区间']:<16}  失败: {r['错误']}")
            continue
        print(f"{r['折']:<4}{r['区间']:<16}{r['训练截止']:<12}"
              f"{r['IC']:>+8.4f}{r['RankIC']:>+9.4f}"
              f"{r['累计']:>+10.2%}{r['年化']:>+10.2%}{r['夏普']:>8.2f}"
              f"{r['最大回撤']:>+11.2%}{r['超额年化']:>+11.2%}{r['超额IR']:>9.2f}")

    print(f"\n【全区间（四折预测拼接）】{FOLDS[0][5]} → {FOLDS[-1][6]}")
    print(f"  累计 {overall['cum_return']:+.2%}   年化 {overall['annual_return']:+.2%}   "
          f"夏普 {overall['sharpe']:.2f}   最大回撤 {overall['max_drawdown']:+.2%}")
    print(f"  超额年化 {overall['excess_annual_return']:+.2%}   超额IR {overall['excess_ir']:.2f}   "
          f"基准累计 {overall['bench_cum_return']:+.2%}")

    print("\n【结论】")
    for line in verdict(rows):
        print(f"  · {line}")
    print()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(
        {"folds": rows, "overall": {k: v for k, v in overall.items() if k != "equity_curve"}},
        ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    # 跟随 --out 命名：写死文件名会让不同 universe 的跑批互相覆盖
    # （全市场那次就把 653 只版的预测冲掉了）
    pred_path = args.out.with_name(args.out.stem.replace("walk_forward", "pred") + ".pkl")
    combined.to_pickle(pred_path)
    logger.info("预测已存 %s", pred_path)
    print(f"已存: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
