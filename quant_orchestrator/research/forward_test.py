"""前向检验：冻结配置 × 一段从未被看过的新时间窗。

预先声明见 `reports/prereg_forward_2026-11-02.md`（跑之前定稿，结果当时不存在）。

和 `walk_forward_confirm.py` 的区别：那是 9 折**历史**样本外，C1 未通过
（均值 +13.15%、p=0.465、复利 100万→2.17万）。这里是**一个真前向窗**
（2026-08-17 ~ 2026-10-30），声明定稿时数据还没下载。

**所有配置常量从 walk_forward_confirm 直接 import** —— 不在本文件里重新定义，
这样「冻结」是机械保证的，不是靠我记得。

功效（声明里已算）：1 个窗口观测 → 95% CI ±46%；5 个非重叠 10 日期 →
可测最小 IC 0.13~0.19，而目标效应量是 0.0835。
**所以这是否证检验，不是确证检验。** 判据只有预先声明里那一条。

数据源也是冻结的一部分：9 折基线建在新浪 qfq 上。实测东财 qfq 会出负价格
（茅台累计分红超过 2010 年股价，收益率相关只有 0.0105）、东财 hfq 虽然干净但
收益率相关 0.988、比值 cv 0.18 —— 换源等于在一个功效本就不足的检验里再加一个
变量，结果不好时分不清是配置失效还是口径变了。所以只用新浪，慢也认。

用法:
    py -3.12 -m quant_orchestrator.research.forward_test
    # 只验机器、不出结论（用已看过的数据跑一遍代码路径）：
    py -3.12 -m quant_orchestrator.research.forward_test --smoke 300
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger
from . import alpha_model as am

# 冻结配置：全部来自 walk_forward_confirm，本文件一个都不许重新定义
from .walk_forward_confirm import (
    COST_ROUND_TRIP,
    COST_ROUND_TRIP_REAL,
    DATA_START,
    EMBARGO_DAYS,
    HORIZON,
    MIN_BARS,
    REBAL_EVERY,
    TOPN,
    TRADING_DAYS,
    annualize,
    pit_universe,
    simulate,
)

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
QLIB_V4 = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v4")
QLIB_V3 = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v3")

# --- 本次前向窗与判据，来自预先声明（在结果不存在时定死）-------------------
TEST_START = "2026-08-17"      # cn_data_v3 末日 2026-08-14 之后第一个交易日
TEST_END = "2026-10-30"        # 2026-11-02 当下最后一个已收盘交易日
KILL_EXCESS = -0.20            # <= 此值 -> 重演 2017/2018 的崩法，配置作废
POSITIVE_EXCESS = 0.20         # >= 此值 -> 一个正数据点（仍不可上仓位）
BLOCK = HORIZON                # 分块 bootstrap 的块长 = 标签周期
N_BOOT = 10000
# --------------------------------------------------------------------------


def segments_for(test_start: str, test_end: str) -> dict:
    """与 walk_forward_confirm.fold_segments 同一套规则，只换测试窗端点。"""
    ts = pd.Timestamp(test_start)
    train_end = ts - pd.Timedelta(days=EMBARGO_DAYS)
    valid_start = train_end - pd.Timedelta(days=180)
    return {
        "train": [DATA_START, (valid_start - pd.Timedelta(days=1)).strftime("%Y-%m-%d")],
        "valid": [valid_start.strftime("%Y-%m-%d"), train_end.strftime("%Y-%m-%d")],
        "test": [test_start, test_end],
    }


def forward_segments() -> dict:
    """冻结窗的切分。"""
    return segments_for(TEST_START, TEST_END)


def rank_ic_series(S: pd.DataFrame, C: pd.DataFrame) -> tuple[pd.Series, int]:
    """逐日 RankIC(score_t, 未来 HORIZON 日收益)。

    LESSONS 1.2：前向窗口越界必须**显式丢弃**并把丢弃数报出来，不能返回一列 NaN
    让下游 dropna 把「没有数据」和「相关为 0」混成同一件事。

    ── 2026-11-02 缺陷记录 —— **不在此处改** ──────────────────────────────
    下面的 `C.loc[dates[j]] / C.loc[d]` 是从**信号日收盘**算起的收益，而信号在
    t 日收盘才产生 —— 这是个 1 日未来函数。项目冻结的标签是
    `am.label_expr(h) = Ref($close,-(h+1))/Ref($close,-1) - 1`，即 t+1 收盘买入。

    实测偏差（同一批打分、同一批票，`research/neutralize.py` 里量的）：

        错口径（t 收盘买入）  IC +0.0581
        冻结标签（t+1 买入）  IC +0.0483
        -> 未来函数把 IC 抬高 0.0098，相对 +20%

    对前向检验的影响：报告的 `rank_ic_mean +0.0852`、CI `[+0.0616, +0.1080]`
    按同比例回推约为 `+0.0708`、`[+0.0512, +0.0898]`。
    **第二条击杀线（RankIC 的 CI 整段落在零以下）修正后仍不触发，裁定不变。**
    但「IC 守住了（+0.0852 ≈ 历史 +0.0835）」这个说法是错的 —— 那是拿被抬高的数
    和干净的数在比；修正后前向 IC **低于**历史值。

    为什么不就地改：窗口已烧掉，冻结的数字必须可复现（同 LESSONS 1.7.2）。
    `simulate()` 用的是 `rets.loc[dates[i+1]]`，**买入日是对的**，所以
    cum_strategy −33.45% 不受此影响。下一次决定性运行必须用冻结标签重写本函数。
    ──────────────────────────────────────────────────────────────────────
    """
    dates = [d for d in S.index if d in C.index]
    ics: dict[pd.Timestamp, float] = {}
    dropped = 0
    for i, d in enumerate(dates):
        j = i + HORIZON
        if j >= len(dates):
            dropped += 1                      # 未来窗口越界 -> 丢掉，不算 0
            continue
        fwd = C.loc[dates[j]] / C.loc[d] - 1.0
        pair = pd.concat([S.loc[d], fwd], axis=1, keys=["s", "r"]).dropna()
        if len(pair) < 100:
            dropped += 1
            continue
        ics[d] = pair["s"].corr(pair["r"], method="spearman")
    return pd.Series(ics, dtype="float64").sort_index(), dropped


def block_bootstrap_ci(x: pd.Series, block: int = BLOCK, n: int = N_BOOT,
                       seed: int = 20261102) -> tuple[float, float]:
    """分块 bootstrap 求均值的 95% CI。

    LESSONS 2.3：同一天跨股票不是独立样本，重叠 h 日标签跨日也不是。
    朴素逐日 t 检验会把有效 n 虚报约 10 倍。块长取 HORIZON。
    """
    v = x.dropna().to_numpy()
    if len(v) < block * 2:
        return (float("nan"), float("nan"))
    starts = np.arange(len(v) - block + 1)
    k = int(np.ceil(len(v) / block))
    rng = np.random.default_rng(seed)
    means = np.empty(n)
    for i in range(n):
        idx = rng.choice(starts, size=k, replace=True)
        means[i] = np.concatenate([v[s:s + block] for s in idx])[:len(v)].mean()
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def run_window(seg: dict, instruments: list[str]) -> dict:
    """训练 -> 打分 -> 模拟 -> 指标。**冻结路径和 smoke 走的是这同一个函数。**"""
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data import D
    from qlib.data.dataset import DatasetH

    handler = am.build_handler(instruments, start=seg["train"][0], end=seg["test"][1],
                               fit_start=seg["train"][0], fit_end=seg["train"][1],
                               label_horizon=HORIZON)
    dataset = DatasetH(handler=handler, segments=seg)
    print("训练中（Alpha158 + LightGBM）…", flush=True)
    model = LGBModel(**am.LGB_PARAMS)
    model.fit(dataset)
    pred = model.predict(dataset, segment="test")
    if isinstance(pred, pd.DataFrame):
        pred = pred.iloc[:, 0]
    S = pred.rename("score").unstack(level="instrument")

    pad_lo = (pd.Timestamp(seg["test"][0]) - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
    pad_hi = (pd.Timestamp(seg["test"][1]) + pd.Timedelta(days=30)).strftime("%Y-%m-%d")
    px = D.features(list(S.columns), ["$close", "$volume"],
                    start_time=pad_lo, end_time=pad_hi)
    C = px["$close"].unstack(level="instrument")
    V = px["$volume"].unstack(level="instrument")
    rets = C.pct_change(fill_method=None)
    common = [c for c in S.columns if c in rets.columns]
    S = S[common]
    print(f"打分覆盖 {len(common)} 只 x {len(S)} 个交易日", flush=True)

    R, turn = simulate(S, rets)
    if R.empty:
        return {"error": "no trades"}

    # simulate() 用的是 T+1 收益且跳过最后一天，基准必须对齐同样的天数
    bench_daily = rets.loc[S.index.min():S.index.max(), common].mean(axis=1, skipna=True)
    B = bench_daily.shift(-1).dropna().iloc[:len(R)]

    cum_s = float((1 + R).prod() - 1)
    cum_b = float((1 + B).prod() - 1)
    eq = (1 + R).cumprod()
    ic, dropped = rank_ic_series(S, C)
    lo, hi = block_bootstrap_ci(ic)
    last = S.iloc[-1].dropna().sort_values(ascending=False).head(TOPN).index

    return {
        "R": R, "B": B, "ic": ic,
        "window": [str(S.index.min().date()), str(S.index.max().date())],
        "trading_days": len(R), "bench_days": len(B), "universe": len(common),
        "cum_strategy": cum_s, "cum_benchmark": cum_b,
        "window_excess": cum_s - cum_b,
        "ann_strategy": annualize(R), "ann_benchmark": annualize(B),
        "vol": float(R.std() * np.sqrt(TRADING_DAYS)),
        "max_drawdown": float((eq / eq.cummax() - 1).min()),
        "turnover_annual": turn,
        "rank_ic_mean": float(ic.mean()) if len(ic) else None,
        "rank_ic_median": float(ic.median()) if len(ic) else None,
        "rank_ic_pos_share": float((ic > 0).mean()) if len(ic) else None,
        "rank_ic_ci95": [lo, hi], "ic_days": len(ic), "ic_dropped": dropped,
        "top_amount_median": float((C[last].iloc[-1] * V[last].iloc[-1]).median()),
    }


def report(m: dict) -> None:
    print("\n" + "=" * 92)
    print(f"窗口 {m['window'][0]} ~ {m['window'][1]}"
          f"（策略 {m['trading_days']} 个交易日，基准 {m['bench_days']} 个，"
          f"池 {m['universe']} 只）")
    print("=" * 92)
    print(f"  策略累计     {m['cum_strategy']:+.2%}        "
          f"等权基准累计 {m['cum_benchmark']:+.2%}")
    print(f"  窗口超额     {m['window_excess']:+.2%}   <- 主口径，判据用这个")
    print(f"  复利年化     策略 {m['ann_strategy']:+.2%} / 基准 {m['ann_benchmark']:+.2%}"
          f" / 超额 {m['ann_strategy'] - m['ann_benchmark']:+.2%}")
    print(f"  年化波动     {m['vol']:.2%}      策略窗口内最大回撤 {m['max_drawdown']:+.2%}")
    print(f"  年化换手     {m['turnover_annual']:.1f}x（9 折期望约 20x）"
          f"   实现成本约 {m['turnover_annual'] * COST_ROUND_TRIP:.2%}/年"
          f"（按冻结值 {COST_ROUND_TRIP:.2%}/往返；真实值 {COST_ROUND_TRIP_REAL:.2%} 下为 "
          f"{m['turnover_annual'] * COST_ROUND_TRIP_REAL:.2%}/年 —— 见 LESSONS 1.7，"
          f"不用来改判）")
    lo, hi = m["rank_ic_ci95"]
    print(f"\n逐日 RankIC  n={m['ic_days']}"
          f"（前向窗口越界丢弃 {m['ic_dropped']} 天，未计为 0）")
    if m["rank_ic_mean"] is not None:
        print(f"  均值 {m['rank_ic_mean']:+.4f}   中位 {m['rank_ic_median']:+.4f}   "
              f"为正 {m['rank_ic_pos_share']:.0%}")
    print(f"  {BLOCK} 日分块 bootstrap 95% CI  [{lo:+.4f}, {hi:+.4f}]"
          f"   （对照：历史 h=10 测得 +0.0835）")
    print(f"\n末日前 {TOPN} 只的成交额中位约 {m['top_amount_median'] / 1e8:.2f} 亿"
          f"（前复权价 x 原始量，仅近似）")


def verdict_for(window_excess: float, ic_hi: float) -> str:
    """预先声明里的唯一一条决策规则。只在冻结路径上调用。"""
    print("\n" + "=" * 92)
    if window_excess <= KILL_EXCESS:
        v = "KILL"
        print(f"[X] 窗口超额 {window_excess:+.2%} <= {KILL_EXCESS:.0%} —— "
              f"在全新数据上重演 2017/2018 的崩法。")
        print("    按预先声明：配置作废，这条线停。")
    elif window_excess >= POSITIVE_EXCESS:
        v = "ONE_POSITIVE_POINT"
        print(f"[O] 窗口超额 {window_excess:+.2%} >= {POSITIVE_EXCESS:+.0%} —— "
              f"一个正的数据点。")
        print("    按预先声明：仍不可上仓位（n=1，95% CI ±46%）。只能说尚未被否证。")
    else:
        v = "UNINFORMATIVE"
        print(f"[-] 窗口超额 {window_excess:+.2%} 落在 [{KILL_EXCESS:.0%}, "
              f"{POSITIVE_EXCESS:+.0%}] 之间 —— 功效不足，无信息（声明里的默认结局）。")
        print("    按预先声明：不得作为任何证据使用，不得据此调参。")
    if np.isfinite(ic_hi) and ic_hi < 0:
        print("[X] 第二条否证：RankIC 的分块 bootstrap CI 整体 < 0 —— 模型方向已反，停。")
    print("=" * 92)
    return v


def main() -> int:
    ap = argparse.ArgumentParser(description="前向检验（冻结配置，单窗口）")
    ap.add_argument("--qlib-dir", type=Path, default=None)
    ap.add_argument("--smoke", type=int, default=0, metavar="N",
                    help="只验代码路径：用 N 只票 + 一段**已经看过**的旧窗口跑一遍，"
                         "不出判据、不落盘。用于在等数据时提前炸出 bug。")
    args = ap.parse_args()

    smoke = args.smoke > 0
    qlib_dir = args.qlib_dir or (QLIB_V3 if smoke else QLIB_V4)
    am.init_qlib(qlib_dir)

    if smoke:
        # 窗口刻意落在 v3 内部（已看过的数据）—— 它检验的是机器，不是策略
        seg = segments_for("2026-06-16", "2026-08-14")
        print("!" * 92)
        print("SMOKE TEST —— 只验代码路径。窗口在已看过的数据里，")
        print("任何数字都**没有任何证据价值**，不出判据、不落盘。")
        print("!" * 92, flush=True)
        universe = pit_universe(seg["valid"][1], qlib_dir=qlib_dir, min_bars=MIN_BARS)
        instruments = universe[:args.smoke]
    else:
        seg = forward_segments()
        print("=" * 92)
        print("前向检验 —— 配置冻结自 walk_forward_confirm，判据见预先声明")
        print("=" * 92)
        print(f"  h={HORIZON} | 前{TOPN}只等权 | 每{REBAL_EVERY}日调仓 | "
              f"成本 {COST_ROUND_TRIP:.2%}/往返（冻结值）")
        print(f"  判据：窗口超额 <= {KILL_EXCESS:.0%} 作废 | "
              f"{KILL_EXCESS:.0%} ~ {POSITIVE_EXCESS:+.0%} 无信息 | "
              f">= {POSITIVE_EXCESS:+.0%} 一个正点")
        instruments = pit_universe(seg["valid"][1], qlib_dir=qlib_dir, min_bars=MIN_BARS)

    print(f"  数据 {qlib_dir}")
    print(f"  train {seg['train']}")
    print(f"  valid {seg['valid']}")
    print(f"  test  {seg['test']}")
    print(f"  隔离带 {EMBARGO_DAYS} 自然日（valid 末 -> test 首）")
    print(f"PIT 池 {len(instruments)} 只"
          f"（截至 {seg['valid'][1]} 已上市满 {MIN_BARS} 根K线）", flush=True)
    if not smoke and len(instruments) < 3000:
        print(f"PIT 池只有 {len(instruments)} 只，远少于 v3 的 5003 —— "
              f"数据集没建成，不要往下跑")
        return 1

    m = run_window(seg, instruments)
    if "error" in m:
        print(f"失败：{m['error']}")
        return 1
    report(m)

    if smoke:
        print("\nSMOKE TEST 结束 —— 机器跑通了，数字扔掉。")
        return 0

    v = verdict_for(m["window_excess"], m["rank_ic_ci95"][1])
    print("\n注意：本窗口数据自此永久失去样本外资格。不许看完结果再改任何一项重跑。")

    out = ROOT / "data" / "alpha_model"
    out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"strategy": m["R"].to_numpy(),
                  "benchmark": m["B"].to_numpy()[:len(m["R"])]}).to_csv(
        out / "forward_test_daily.csv", index=False, encoding="utf-8-sig")
    m["ic"].to_frame("rank_ic").to_csv(out / "forward_test_ic.csv", encoding="utf-8-sig")
    payload = {k: val for k, val in m.items() if k not in ("R", "B", "ic")}
    payload["verdict"] = v
    (out / "forward_test_result.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已存：{out / 'forward_test_result.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
