"""标签周期扫描 —— 把「信号速度」和「可承担的换手」对上。

## 为什么做这个

`portfolio_units` 实测出的链条断点是**换手**，不是因子：

    无约束最优解每天要换 108% 的持仓 → 被 10% 换手上限一卡
    转换系数 TC 从 0.619 掉到 0.224（损失 64%）

根因是 Alpha158 默认标签 `Ref($close,-2)/Ref($close,-1)-1` 只有 **1 日前瞻**，
模型每天重排序，信号天生比换手预算快一个数量级。

**拉长标签周期是唯一不需要新数据、只动一个变量就能对冲成本的杠杆。**
这里把整条链一次量完：标签周期 → IC → 信号自相关 → 组合换手 → 成本 → 净 IR。

## 必须先修的泄漏

`SEGMENTS` 里 valid 结束 2024-06-30、test 开始 2024-07-01，**只隔 1 天**。
标签往后看 h+1 天，h=60 时 valid 末尾 60 天的标签整个落在 test 段里 ——
模型在训练时就见过测试期的价格。`alpha_model.build_handler` 的 docstring
写了「隔离带必须同步加宽（调用方负责）」，但此前没有调用方负责过。
`embargo_segments()` 按 h 自动加宽，`test_embargo_scales_with_horizon` 钉住。

## 口径

  · 宽度用**残差**（剥掉当日全市场等权）—— 实测残差平均两两相关 0.003，
    所以 N 只票的 alpha 宽度就是 N，不是绝对收益口径下的 3~5。
  · 成本**不是常数**，是 `资金/持仓数` 的函数 —— 5 元最低佣金让小账户的
    摩擦成倍上升。全部从 `paper.fees` 取，见 `cost_round_trip()`。
  · 调仓频率跟着标签周期走：h 日标签就每 h 日调一次。

## 2026-11-02 修正的错误假设

原来写死 `COST_ROUND_TRIP = 0.0015`，并在注释里声称"和 intraday_t 同源"。
两句都不对：

    0.15% 反解 = 单笔 1 万元 且 滑点为零  →  TOPN=50 即隐含 50 万本金
    intraday_t 用的是单笔 2 万元           →  只手续费 0.10%，口径根本不同
    15 万本金 / 50 只 = 单笔 3000 元       →  含滑点 0.58%，是写死值的 3.9 倍

**所有基于 0.15% 得出的净 IR 结论，对 15 万的账户都偏乐观。** 这不是调参，
是改一个错误假设 —— 它在前向检验之前就是错的，和前向检验的结果无关。

**这是刻画，不是假设检验** —— 报告全部周期，不挑最好的那个。
真要上仓位，得对选中的周期做一次独立的预先声明检验。

用法:
    py -3.12 -m quant_orchestrator.research.horizon_sweep --n-stocks 1200
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger
from ..paper import fees
from . import alpha_model as am

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
HORIZONS = (1, 5, 10, 20, 60)
TOPN = 50                 # 组合持仓数（受一手约束，见 fees.max_names）
CAPITAL = 150_000         # 账户规模 —— 成本是它的函数，改它会改掉所有净 IR
TRADING_DAYS = 244


def cost_round_trip(capital: float = CAPITAL, topn: int = TOPN,
                    slippage: float | None = None) -> float:
    """往返成本 = f(单笔金额)。单笔 = 资金/持仓数。

    写死成常数就等于偷偷固定了账户规模。`slippage=None` 取 fees 的默认值
    （纸上交易实际在用的 0.1%/边）；传 0 得到"只手续费"口径。
    """
    kw = {} if slippage is None else {"slippage": slippage}
    return fees.round_trip_pct(capital / max(topn, 1), **kw)


COST_ROUND_TRIP = cost_round_trip()   # 回填默认值，调用方签名不变
EXTRA_EMBARGO = 5         # 标签窗口之外再多留几天


def embargo_segments(horizon: int) -> dict:
    """按标签周期加宽 valid→test 隔离带。

    不加宽 = 训练时见过测试期价格。h=60 时泄漏 60 个交易日，
    IC 会被抬得非常好看，而且**不报任何错**。
    """
    tr, va, te = (am.SEGMENTS["train"], am.SEGMENTS["valid"], am.SEGMENTS["test"])
    gap = horizon + EXTRA_EMBARGO
    new_valid_end = (pd.Timestamp(va[1]) - pd.Timedelta(days=int(gap * 1.5))).strftime("%Y-%m-%d")
    return {"train": list(tr), "valid": [va[0], new_valid_end], "test": list(te)}


def signal_autocorr(pred: pd.Series, lag: int) -> float:
    """打分的横截面秩自相关：1 = 完全不变，0 = 完全重排。"""
    by_day = {d: g.droplevel("datetime") for d, g in pred.groupby(level="datetime")}
    days = sorted(by_day)
    vals = []
    for i in range(lag, len(days)):
        a, b = by_day[days[i - lag]], by_day[days[i]]
        common = a.index.intersection(b.index)
        if len(common) < 50:
            continue
        vals.append(a[common].corr(b[common], method="spearman"))
    return float(np.mean(vals)) if vals else np.nan


def topn_turnover(pred: pd.Series, topn: int, every: int) -> float:
    """每 `every` 日重选前 topn，测单次换手（0~1）。"""
    by_day = {d: g.droplevel("datetime") for d, g in pred.groupby(level="datetime")}
    days = sorted(by_day)[::every]
    prev, outs = None, []
    for d in days:
        cur = set(by_day[d].nlargest(topn).index)
        if prev is not None:
            outs.append(1.0 - len(cur & prev) / topn)
        prev = cur
    return float(np.mean(outs)) if outs else np.nan


TURNOVER_BUDGET = 0.10     # 每日换手上限（生产配置）
TC_UNCONSTRAINED = 0.619   # 实测：不加换手约束时的转换系数
PORTFOLIO_VOL = 0.20       # 事前波动目标，用来把成本折成 IR 拖累


def implied_ir(ic: float, autocorr: float, turn: float, horizon: int,
               annual_cost: float, topn: int | None = None) -> dict:
    """把 IC / 自相关 / 换手 合成 IR。**这是估算，不是测量。**

    两处必须修正，否则会算出荒谬的数（初版就算出了 h=1 净IR 3.53 ——
    那是世界顶级基金的水平，一眼假）：

    1. **宽度要按信号自相关打折**。`TOPN × 244/h` 把每次调仓当独立赌注，
       但 h=1 时自相关 0.52，连续调仓共享大半信息。有效调仓数 ≈ (244/h)×(1-ρ)。
    2. **TC 不是 1**。它取决于信号的自然换手能否装进换手预算：

           TC = TC_无约束 × min(1, sqrt(预算 / 日均换手))

       校验：h=1 日均换手 70.9% → 推算 TC 0.233，`portfolio_units` 实测 0.224。
       h≥10 时日均换手 ≤8.3%，落在预算内 → 取无约束值。

    即便如此，绝对值仍不可当预测用（叠了三层估计）。**可信的是排序**，
    而排序主要由「年化成本」和「TC 是否被约束咬住」决定，这两个是直接测量。

    `topn` 可覆盖模块默认值 —— 宽度必须能随资金变，因为一手约束把小账户的
    持仓数物理地卡住了（`capital_frontier` 在用）。
    """
    daily_turn = turn / max(horizon, 1)
    tc = TC_UNCONSTRAINED * min(1.0, float(np.sqrt(TURNOVER_BUDGET / daily_turn)))
    eff_rebal = (TRADING_DAYS / max(horizon, 1)) * (1.0 - autocorr)
    breadth = (TOPN if topn is None else topn) * eff_rebal
    gross = ic * float(np.sqrt(max(breadth, 0.0)))
    drag = annual_cost / PORTFOLIO_VOL
    return {"日均换手": daily_turn, "TC": tc, "有效调仓": eff_rebal,
            "毛IR": gross, "成本拖累": drag, "净IR": tc * gross - drag}


def run_horizon(qlib_dir: Path, instruments: list[str], horizon: int) -> dict:
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data.dataset import DatasetH
    from qlib.data.dataset.handler import DataHandlerLP

    seg = embargo_segments(horizon)
    logger.info("h=%d 隔离后 valid 结束 %s（原 %s）", horizon,
                seg["valid"][1], am.SEGMENTS["valid"][1])
    handler = am.build_handler(instruments, fit_end=seg["train"][1],
                               label_horizon=horizon)
    dataset = DatasetH(handler=handler, segments=seg)
    model = LGBModel(**am.LGB_PARAMS)
    model.fit(dataset)

    pred = model.predict(dataset, segment="test")
    if isinstance(pred, pd.DataFrame):
        pred = pred.iloc[:, 0]
    pred.name = "score"
    label = dataset.prepare("test", col_set="label",
                            data_key=DataHandlerLP.DK_R).iloc[:, 0].rename("label")
    df = pd.concat([pred, label], axis=1).dropna()
    if df.empty:
        return {"horizon": horizon, "error": "no overlap"}

    by_day = df.groupby(level="datetime")
    ric = by_day.apply(lambda x: x["score"].corr(x["label"], method="spearman"))
    ric = ric.dropna()

    # 每 horizon 日调一次仓
    turn = topn_turnover(pred, TOPN, max(horizon, 1))
    ac = signal_autocorr(pred, max(horizon, 1))

    rebal_per_year = TRADING_DAYS / max(horizon, 1)
    annual_turnover = turn * rebal_per_year
    annual_cost = annual_turnover * COST_ROUND_TRIP
    ic_mean = float(ric.mean())
    r = {"horizon": horizon, "RankIC": ic_mean,
         "ICIR": float(ic_mean / ric.std()) if ric.std() else np.nan,
         "IC天数": len(ric), "信号自相关": ac, "单次换手": turn,
         "年调仓次数": rebal_per_year, "年化换手": annual_turnover,
         "年化成本": annual_cost}
    r.update(implied_ir(ic_mean, ac, turn, horizon, annual_cost))
    return r


def main() -> int:
    ap = argparse.ArgumentParser(description="标签周期扫描")
    ap.add_argument("--qlib-dir", type=Path,
                    default=Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v3"))
    ap.add_argument("--n-stocks", type=int, default=1200)
    ap.add_argument("--horizons", type=str, default=",".join(map(str, HORIZONS)))
    args = ap.parse_args()

    am.init_qlib(args.qlib_dir)
    syms = am.stock_universe(args.qlib_dir, min_bars=500)
    if args.n_stocks and args.n_stocks < len(syms):
        syms = sorted(np.random.default_rng(11).choice(syms, args.n_stocks, replace=False))
    print(f"股票池 {len(syms)} 只 | 前 {TOPN} 只组合 | 本金 {CAPITAL:,.0f} 元")
    print(f"单笔 {CAPITAL/TOPN:,.0f} 元 → 往返成本 {COST_ROUND_TRIP*100:.3f}%"
          f"（最低佣金在 {fees.floor_binds_below():,.0f} 元以下开始咬人）")
    print(f"训练段 {am.SEGMENTS['train']} | 测试段 {am.SEGMENTS['test']}\n")

    rows = []
    for h in [int(x) for x in args.horizons.split(",")]:
        print(f"── 训练 h={h} …", flush=True)
        try:
            r = run_horizon(args.qlib_dir, syms, h)
        except Exception as exc:
            logger.exception("h=%d 失败", h)
            r = {"horizon": h, "error": str(exc)[:80]}
        rows.append(r)
        if "error" not in r:
            print(f"   RankIC {r['RankIC']:+.4f}  自相关 {r['信号自相关']:.3f}  "
                  f"单次换手 {r['单次换手']:.1%}  净IR {r['净IR']:+.3f}", flush=True)

    R = pd.DataFrame(rows)
    print("\n" + "=" * 104)
    print("标签周期扫描（刻画，不是假设检验；全部报告，不挑最好的）")
    print("=" * 104)
    cols = ["horizon", "RankIC", "ICIR", "信号自相关", "单次换手", "日均换手",
            "年化换手", "年化成本", "TC", "有效调仓", "毛IR", "成本拖累", "净IR"]
    disp = R.reindex(columns=cols).copy()
    for c in ("RankIC", "ICIR", "信号自相关", "TC", "毛IR", "成本拖累", "净IR"):
        disp[c] = disp[c].map(lambda v: f"{v:+.3f}" if pd.notna(v) else "-")
    for c in ("单次换手", "日均换手", "年化换手", "年化成本"):
        disp[c] = disp[c].map(lambda v: f"{v:.1%}" if pd.notna(v) else "-")
    disp["有效调仓"] = disp["有效调仓"].map(lambda v: f"{v:.1f}" if pd.notna(v) else "-")
    print(disp.to_string(index=False))

    out = ROOT / "data" / "alpha_model" / "horizon_sweep.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(R.to_json(orient="records", force_ascii=False), "utf-8")
    print(f"\n已存：{out}")
    print("\n注：净IR 假设 TC=1（信号完全落地）。实测 TC 在 0.22~0.62 之间，")
    print("    所以真实净IR 要在此基础上再乘 TC —— 这张表比较的是**相对**优劣。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
