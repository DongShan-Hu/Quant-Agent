"""确证性检验：全A股打分 + 10日调仓，在 9 个滚动年度样本外段上。

## 这是什么

前面的探索测出：全池 5007 只、h=10 标签、每 10 日调仓、前 50 只等权，
在 2024-07~2026-08 上年化超额 **+18.57%**、IR **1.739**。

但那是**一个测试段**，而且是我在至少 80 种组合（5 个标签周期 × 8 种执行方式
× 2 个池子）里挑出来的最好的一个。**这和当年那 15 个策略的回测没有本质区别。**

这里做唯一能救它的事：**冻结配置，在从没碰过的历史上滚动重训验证。**

## 预先声明（2026-08-16 定稿，经用户确认后冻结）

**冻结的配置**（任何一项都不许在看到结果后调整）：

    标签周期 h = 10 个交易日
    股票池   = cn_data_v3 全池，min_bars >= 500
    调仓     = 每 10 个交易日
    组合     = 打分前 50 名，等权
    成本     = 0.15% / 往返（限价单口径）
    基准     = 同池等权

**样本**：2017~2025 共 9 个年度测试段，滚动重训。
每折训练窗口自 2010-01-01 起、到测试段开始前留 h+15 个自然日隔离带。

> ⚠️ **为什么是 2017 起而不是 2015 起（v1 声明是 11 折）**：v1 跑出
> 2015 年超额 +642%、2016 年 +1157%、IR 20.93 —— 物理上不可能。查出两个 bug
> （见下）。bug 修了，但**我已经看过那两折的结果，它们不再是样本外**，
> 所以从样本里剔除。折数 11→9，功效下降 —— 这是我犯错的代价，
> 不该靠放宽判据来补。判据一字未改。

## v1 的两个 bug（都已修，各有回归测试）

**1. 股票池不是 PIT（主因，是未来函数）**
`stock_universe(min_bars=500)` 按**全历史**数K线。`instruments/all.txt` 显示
2015 年之后上市的有 2000+ 只，它们在 2015 年那折里全被放进了池子 ——
等于告诉 2015 年的模型「这些票将来会上市」。A股次新股上市后连续涨停，
回测收益因此变成 +735%。改为 `pit_universe()`：逐折只取**该折训练截止日之前
已上市满 min_bars 个交易日**的票。

**2. 年化用了算术口径**
`mean × 244` 在高波动年份系统性高估（2015-2016 全池等权：算术 +38.2% vs
复利 +32.8%）。改为复利 `(1+r).prod()**(244/n) - 1`。

（第三个怀疑——复牌跳空——**已排除**：2015-2016 单日涨跌幅 >11% 的观测是 0 个，
qlib 数据本身干净。）

**确证性检验 = 3 个，Bonferroni 阈值 p < 0.05/3 = 0.0167**

    C1  9 个年度超额的均值 > 0         ← 主检验（单样本 t 检验）
    C2  9 个年度 IR 的均值 > 0
    C3  超额为正的年份数（符号检验，H0: p=0.5）

**失败判据（两条，任一触发即作废）**：

    · C1 的 p >= 0.0167              → 不能推广，停
    · 年度超额均值 < 3%               → 即使显著也没有经济意义，停

**通过也不等于可以上仓位** —— 它只说明这个配置在 9 个年份上没有被证伪。

## 已知的残余偏差（写在跑之前）

  · cn_data_v3 **没有已退市股票**（新浪/东财都不提供历史行情，实测 6/6 失败）。
    2010-2018 期间退市仅 44 只、2019 后 253 只，所以近几折的偏差更重。
  · 前复权价，未建模涨跌停不可成交、停牌、ST 的 ±5% 限制。
  · 等权基准也来自同一个（有偏的）池子，两边同向，差额受影响较小。

用法:
    py -3.12 -m quant_orchestrator.research.walk_forward_confirm
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from ..log import get_logger
from . import horizon_sweep as _hs
from . import alpha_model as am

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
QLIB_V3 = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v3")

# ─── 预先声明，冻结。改任何一项都必须同时改 test_walk_forward_confirm.py ───
HORIZON = 10
TOPN = 50
REBAL_EVERY = 10
CAPITAL = 150_000                          # 2026-11-02 补记：本金一直没写进预先声明

# ── 2026-11-02 成本修正记录 —— **冻结值不在此处改** ─────────────────────
# 0.0015 是错的。反解它：(10 + 0.0005A)/A = 0.0015 -> A = 1 万元/笔，且滑点必须
# 为 0。TOPN=50 时这相当于偷偷假定了 50 万本金。15 万本金分 50 只是单笔 3000 元，
# 真实往返 0.583%（含 fees.SLIPPAGE 双边 0.1%），是写死值的 3.9 倍。
# 详见 LESSONS.md 1.7 与 research/capital_frontier.py。
#
# 为什么不直接把 0.0015 改掉：
#   1. 这是冻结的预先声明块。9 折结果（均值 +13.15%、复利 −97.8%）和
#      2026-08-17~10-30 的前向检验都是在 0.0015 之下产生的，改掉就不可复现。
#   2. 前向检验的窗口已经烧掉。**看过结果之后动成本参数，无论方向，
#      都是预先声明制度要防的那件事。** 哪怕这次修正是让结论更差。
#
# 已知的方向（报告，但不用来改判）：
#   窗口累计换手 4.036 -> 旧成本吃掉 0.605%，真实成本吃掉 2.354%，差 1.749pp
#   冻结超额 −18.96%（击杀线 −20%，未触发）-> 按真实成本约 −20.70%，会触发
#   两条独立证据现在指向同一边，但**冻结的裁定仍然是 UNINFORMATIVE**。
#
# 怎么用：复现旧结果用 COST_ROUND_TRIP；下一次决定性运行必须用
#   COST_ROUND_TRIP_REAL，并在开跑**之前**把它和 CAPITAL 一起写进预先声明。
COST_ROUND_TRIP = 0.0015                   # 冻结值，仅用于复现 2026-11-02 之前的结果
COST_ROUND_TRIP_REAL = _hs.cost_round_trip(CAPITAL, TOPN)   # 0.00583
# ───────────────────────────────────────────────────────────────────────

MIN_BARS = 500
DATA_START = "2010-01-01"
TEST_YEARS = tuple(range(2017, 2026))      # 9 折（2015/2016 已被 v1 污染，剔除）
EMBARGO_DAYS = HORIZON + 15                # 自然日
N_CONFIRMATORY = 3
ALPHA = 0.05
BONFERRONI = ALPHA / N_CONFIRMATORY        # 0.016667
MIN_ECONOMIC_EXCESS = 0.03                 # 年度超额均值低于此值即使显著也作废
TRADING_DAYS = 244
# ──────────────────────────────────────────────────────────────────────────


def listing_dates(qlib_dir: Path = QLIB_V3) -> pd.Series:
    """逐股上市（首个有数据）日期，来自 instruments/all.txt。"""
    rows = []
    for ln in (qlib_dir / "instruments" / "all.txt").read_text("utf-8").splitlines():
        parts = ln.split("\t")
        if len(parts) >= 2:
            rows.append((parts[0].strip(), parts[1].strip()))
    s = pd.Series({k: pd.Timestamp(v) for k, v in rows})
    return s


def pit_universe(as_of: str | pd.Timestamp, qlib_dir: Path = QLIB_V3,
                 min_bars: int = MIN_BARS) -> list[str]:
    """**时点股票池**：只取 `as_of` 之前已上市满 min_bars 个交易日的票。

    这是 v1 的致命 bug 所在。`stock_universe(min_bars=500)` 按**全历史**数K线，
    于是 2015 年那一折的池子里混进了 2015~2026 年才上市的 2000+ 只票 ——
    等于提前知道「谁将来会上市」。A股次新股上市后连续涨停，
    回测收益因此飙到 +735%、IR 9.99。

    起始日期直接读 `instruments/all.txt` 的第二列（qlib 自己维护的上市区间）。
    """
    from qlib.data import D
    as_of = pd.Timestamp(as_of)
    cal = pd.DatetimeIndex(D.calendar(start_time=DATA_START,
                                      end_time=as_of.strftime("%Y-%m-%d")))
    if len(cal) <= min_bars:
        return []
    cutoff = cal[-min_bars]          # 上市日须早于此，才够 min_bars 根K线
    starts = listing_dates(qlib_dir)
    ok = []
    for sym, st in starts.items():
        code = sym[2:]
        if (sym.startswith("SH") and code.startswith("000")) or \
           (sym.startswith("SZ") and code.startswith("399")):
            continue                 # 指数
        if st <= cutoff:
            ok.append(sym)
    return sorted(ok)


def annualize(daily: pd.Series) -> float:
    """复利年化。算术 `mean×244` 在高波动年份系统性高估（v1 的第二个 bug）。"""
    d = pd.Series(daily).dropna()
    if d.empty:
        return float("nan")
    growth = float((1.0 + d).prod())
    if growth <= 0:
        return -1.0
    return growth ** (TRADING_DAYS / len(d)) - 1.0


def fold_segments(test_year: int) -> dict:
    """训练自 2010 起，到测试段开始前留隔离带；末段切一小片做 valid。"""
    test_start = pd.Timestamp(f"{test_year}-01-01")
    test_end = pd.Timestamp(f"{test_year}-12-31")
    train_end = test_start - pd.Timedelta(days=EMBARGO_DAYS)
    valid_start = train_end - pd.Timedelta(days=180)
    return {
        "train": [DATA_START, (valid_start - pd.Timedelta(days=1)).strftime("%Y-%m-%d")],
        "valid": [valid_start.strftime("%Y-%m-%d"), train_end.strftime("%Y-%m-%d")],
        "test": [test_start.strftime("%Y-%m-%d"), test_end.strftime("%Y-%m-%d")],
    }


def simulate(S: pd.DataFrame, rets: pd.DataFrame) -> tuple[pd.Series, float]:
    """固定周期调仓、等权持有。返回 (逐日净收益, 年化换手)。"""
    dates = [d for d in S.index if d in rets.index]
    held: set[str] = set()
    rr, tt = [], []
    for i, d in enumerate(dates):
        s = S.loc[d].dropna()
        if len(s) < TOPN * 2:
            continue
        if i % REBAL_EVERY == 0 or not held:
            new = set(s.sort_values(ascending=False).head(TOPN).index)
            changed = len(held ^ new) if held else len(new)
            tt.append(changed / max(len(new), 1) / 2 if held else 1.0)
            held = new
        else:
            tt.append(0.0)
        if i + 1 < len(dates) and held:
            r = rets.loc[dates[i + 1], list(held)].mean(skipna=True)
            rr.append((r if np.isfinite(r) else 0.0) - tt[-1] * COST_ROUND_TRIP)
    return (pd.Series(rr, dtype="float64"),
            float(np.mean(tt) * TRADING_DAYS) if tt else np.nan)


def run_fold(test_year: int) -> dict:
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data import D
    from qlib.data.dataset import DatasetH

    seg = fold_segments(test_year)
    # ⚠️ 逐折重建时点股票池 —— 用全历史 min_bars 就是未来函数（v1 的主 bug）
    instruments = pit_universe(seg["valid"][1])
    logger.info("%d 折 PIT 池 %d 只（截至 %s 已上市满 %d 根K线）",
                test_year, len(instruments), seg["valid"][1], MIN_BARS)
    handler = am.build_handler(instruments, start=seg["train"][0], end=seg["test"][1],
                               fit_start=seg["train"][0], fit_end=seg["train"][1],
                               label_horizon=HORIZON)
    dataset = DatasetH(handler=handler, segments=seg)
    model = LGBModel(**am.LGB_PARAMS)
    model.fit(dataset)
    pred = model.predict(dataset, segment="test")
    if isinstance(pred, pd.DataFrame):
        pred = pred.iloc[:, 0]
    S = pred.rename("score").unstack(level="instrument")

    pad_lo = (pd.Timestamp(seg["test"][0]) - pd.Timedelta(days=20)).strftime("%Y-%m-%d")
    pad_hi = (pd.Timestamp(seg["test"][1]) + pd.Timedelta(days=20)).strftime("%Y-%m-%d")
    px = D.features(list(S.columns), ["$close"], start_time=pad_lo, end_time=pad_hi)
    C = px["$close"].unstack(level="instrument")
    rets = C.pct_change(fill_method=None)
    common = [c for c in S.columns if c in rets.columns]
    S = S[common]

    R, turn = simulate(S, rets)
    if R.empty:
        return {"年份": test_year, "error": "no trades"}
    ann = annualize(R)                       # 复利，不是 mean*244
    vol = float(R.std() * np.sqrt(TRADING_DAYS))
    seg_r = rets.loc[S.index.min():S.index.max(), common]
    bench = annualize(seg_r.mean(axis=1, skipna=True))
    excess = ann - bench
    return {"年份": test_year, "只数": len(common), "交易日": len(R),
            "年化收益": ann, "等权基准": bench, "超额": excess,
            "年化波动": vol, "IR": excess / vol if vol else np.nan,
            "年化换手": turn}


def main() -> int:
    ap = argparse.ArgumentParser(description="滚动确证性检验")
    ap.add_argument("--years", type=str, default=",".join(map(str, TEST_YEARS)))
    args = ap.parse_args()

    am.init_qlib(QLIB_V3)

    print("=" * 96)
    print("确证性检验 —— 配置已冻结，不许事后调整")
    print("=" * 96)
    print(f"  h={HORIZON} | 前{TOPN}只等权 | 每{REBAL_EVERY}日调仓 | "
          f"成本 {COST_ROUND_TRIP:.2%}/往返 | 池：逐折 PIT 重建")
    print(f"  测试段 {args.years}")
    print(f"  确证检验 {N_CONFIRMATORY} 个，Bonferroni p < {BONFERRONI:.4f}")
    print(f"  失败判据：C1 不显著，或年度超额均值 < {MIN_ECONOMIC_EXCESS:.0%}")
    print("=" * 96)

    rows = []
    for y in [int(x) for x in args.years.split(",")]:
        print(f"\n── {y} 年（训练至 {fold_segments(y)['valid'][1]}）…", flush=True)
        try:
            r = run_fold(y)
        except Exception as exc:
            logger.exception("%d 失败", y)
            r = {"年份": y, "error": str(exc)[:70]}
        rows.append(r)
        if "error" not in r:
            print(f"   收益 {r['年化收益']:+.2%}  基准 {r['等权基准']:+.2%}  "
                  f"超额 {r['超额']:+.2%}  IR {r['IR']:+.2f}", flush=True)

    R = pd.DataFrame([r for r in rows if "error" not in r])
    if len(R) < 3:
        print("\n有效折数不足，无法检验")
        return 1

    print("\n" + "=" * 96)
    print("逐年结果")
    print("=" * 96)
    disp = R.copy()
    for c in ("年化收益", "等权基准", "超额", "年化波动"):
        disp[c] = disp[c].map(lambda v: f"{v:+.2%}")
    disp["IR"] = disp["IR"].map(lambda v: f"{v:+.2f}")
    disp["年化换手"] = disp["年化换手"].map(lambda v: f"{v:.1f}x")
    print(disp.to_string(index=False))

    ex, ir = R["超额"], R["IR"]
    t1, p1 = stats.ttest_1samp(ex, 0.0)
    t2, p2 = stats.ttest_1samp(ir.dropna(), 0.0)
    n_pos = int((ex > 0).sum())
    p3 = stats.binomtest(n_pos, len(ex), 0.5, alternative="greater").pvalue

    print("\n" + "=" * 96)
    print(f"确证性检验（{len(R)} 折，Bonferroni p < {BONFERRONI:.4f}）")
    print("=" * 96)
    res = pd.DataFrame([
        {"检验": "C1 年度超额均值>0（主）", "统计量": f"t={t1:+.2f}",
         "值": f"{ex.mean():+.2%}", "p值": p1, "通过": "是" if p1 < BONFERRONI else "否"},
        {"检验": "C2 年度IR均值>0", "统计量": f"t={t2:+.2f}",
         "值": f"{ir.mean():+.2f}", "p值": p2, "通过": "是" if p2 < BONFERRONI else "否"},
        {"检验": "C3 超额为正年数", "统计量": f"{n_pos}/{len(ex)}",
         "值": f"{n_pos/len(ex):.0%}", "p值": p3, "通过": "是" if p3 < BONFERRONI else "否"},
    ])
    res["p值"] = res["p值"].map(lambda v: f"{v:.5f}")
    print(res.to_string(index=False))

    c1_ok = p1 < BONFERRONI
    econ_ok = ex.mean() >= MIN_ECONOMIC_EXCESS
    print(f"\n年度超额均值 {ex.mean():+.2%}  中位数 {ex.median():+.2%}  "
          f"标准差 {ex.std():.2%}  最差年份 {ex.min():+.2%}")
    if not c1_ok:
        print("\n❌ C1 未通过 —— 配置不能推广，按预先声明作废")
    elif not econ_ok:
        print(f"\n❌ 超额均值 {ex.mean():.2%} < {MIN_ECONOMIC_EXCESS:.0%} —— "
              f"即使显著也没有经济意义，作废")
    else:
        print("\n✅ C1 通过且有经济意义 —— 该配置在 11 个年度样本外未被证伪")
        print("   但这**不等于可以上仓位**：残余偏差见模块 docstring")

    out = ROOT / "data" / "alpha_model" / "walk_forward_confirm.csv"
    R.to_csv(out, index=False, encoding="utf-8-sig")
    print(f"\n已存：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
