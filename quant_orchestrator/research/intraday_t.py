"""做T的机械规则检验 —— 日内偏离开盘价，反向/顺向开腿。

## 为什么只剩这一条路值得测

宽度公式 `IR = TC × IC × √宽度` 代入实测值后：

    有效独立持仓 2.45 只（名义 7.3 只，A股同涨同跌，随机选 8 只也只有 2.99）
    月频调仓 → 每年 29 个独立下注 → IR ≈ 0.021 → 要 9000 年才能确认非零

横截面选股在这个资金量上是算术上不成立的。**小资金的宽度只能来自频率**：
做T 一只票一年 244 次下注，是月频持股 8 只（96 次）的 2.5 倍。

而且这是唯一验证周期以「月」计的方向 —— 其余全部以「十年」计。

## 预先声明（2026-08-16 定稿，冻结；改常量必须同时改测试）

    H0: 该规则扣除真实成本后的单笔净期望 = 0

    确证性检验 = 3(θ) × 2(δ) × 2(方向) = 12 个
    Bonferroni 阈值 p < 0.05/12 = 0.004167

    **主检验统计量 = 按交易日聚合后的 t 检验**（约 42 个日观测）。
    同一天跨股票的交易高度相关，朴素 t 检验会把 n 虚报成几千，
    p 值假到没边。逐笔的朴素检验只作描述性对照。

    通过判据：净期望 > 0 且 日聚合 p < 0.004167 且笔数 ≥ 200
    失败判据：无一格通过 → 机械日内规则在此样本上不成立，停，不找补丁

## 已知局限（写在跑之前）

5 分钟 × 42 天是新浪接口的硬上限（固定 1970 根 K 线），**42 天 = 一个行情段**。
所以：**不通过 = 较强否定；通过 ≠ 结论**，只是个必须往前滚动验证的假设。

用法:
    py -3.12 -m quant_orchestrator.research.intraday_t
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from ..log import get_logger
from ..paper import fees
from . import minute_data as md

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]

# ─── 预先声明，冻结 ────────────────────────────────────────────────────────
THETA_GRID = (0.005, 0.010, 0.015)     # 开腿：偏离开盘价
DELTA_GRID = (0.003, 0.005)            # 平腿：回归带
DIRECTIONS = ("均值回归", "趋势")
N_CONFIRMATORY = len(THETA_GRID) * len(DELTA_GRID) * len(DIRECTIONS)   # 12
ALPHA = 0.05
BONFERRONI = ALPHA / N_CONFIRMATORY
NOTIONAL = 20_000.0                    # 单笔金额：避开 5 元最低佣金主导
MIN_TRADES = 200
PERIOD = "5"
# ──────────────────────────────────────────────────────────────────────────


def round_trip_cost_pct(notional: float = NOTIONAL, slippage: float = 0.0) -> float:
    """限价单口径：佣金（含5元最低）+ 印花税。滑点默认 0，作敏感性分析时传入。"""
    return fees.round_trip_cost(notional) / notional + 2 * slippage


def replay_day(bars: pd.DataFrame, theta: float, delta: float,
               reversion: bool) -> tuple[float, int] | None:
    """单个股票日，最多开一次腿。返回 (毛收益率, 持有的bar数)。

    开腿：|close/开盘 - 1| >= theta
    平腿：|close/开盘 - 1| <= delta（回归带内），或收盘强平
    """
    if len(bars) < 4:
        return None
    ref = float(bars["open"].iloc[0])
    if not np.isfinite(ref) or ref <= 0:
        return None
    side, entry, entry_i = 0, np.nan, -1
    for i in range(1, len(bars)):
        px = float(bars["close"].iloc[i])
        if not np.isfinite(px):
            continue
        dev = px / ref - 1.0
        if side == 0:
            if abs(dev) >= theta:
                s = int(np.sign(dev))
                side = -s if reversion else s      # 回归=反着做，趋势=顺着做
                entry, entry_i = px, i
        elif abs(dev) <= delta:
            return side * (px / entry - 1.0), i - entry_i
    if side != 0:
        px = float(bars["close"].iloc[-1])
        return side * (px / entry - 1.0), len(bars) - 1 - entry_i
    return None


def run_cell(panel: dict[str, pd.DataFrame], theta: float, delta: float,
             reversion: bool, cost: float) -> pd.DataFrame:
    rows = []
    for code, df in panel.items():
        df = df.copy()
        df["日"] = df["datetime"].dt.date
        for day, bars in df.groupby("日"):
            r = replay_day(bars, theta, delta, reversion)
            if r is None:
                continue
            gross, held = r
            rows.append({"日": day, "代码": code, "毛": gross,
                         "净": gross - cost, "持有bar": held})
    return pd.DataFrame(rows)


def evaluate(T: pd.DataFrame) -> dict:
    """主检验按交易日聚合；逐笔朴素检验只作对照。"""
    if T.empty:
        return {"笔数": 0}
    daily = T.groupby("日")["净"].mean()
    out = {"笔数": len(T), "日数": len(daily),
           "净均值": T["净"].mean(), "胜率": float((T["净"] > 0).mean()),
           "毛均值": T["毛"].mean()}
    if len(daily) >= 3:
        t, p = stats.ttest_1samp(daily, 0.0)
        out["日聚合t"], out["日聚合p"] = t, p
    if len(T) >= 3:
        t2, p2 = stats.ttest_1samp(T["净"], 0.0)
        out["朴素t"], out["朴素p"] = t2, p2
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="做T机械规则检验")
    ap.add_argument("--slippage", type=float, default=0.0,
                    help="单边滑点（敏感性分析用；主检验为 0，限价单口径）")
    args = ap.parse_args()

    panel = md.load_panel(PERIOD)
    if not panel:
        print(f"没有分钟数据。先跑：\n"
              f"  py -3.12 -m quant_orchestrator.research.minute_data "
              f"--n-stocks 300 --period {PERIOD}")
        return 1
    total_days = sum(df["datetime"].dt.date.nunique() for df in panel.values())
    cost = round_trip_cost_pct(NOTIONAL, args.slippage)

    print("=" * 92)
    print(f"做T机械规则检验 | {len(panel)} 只 × 中位 "
          f"{int(np.median([df['datetime'].dt.date.nunique() for df in panel.values()]))} 天"
          f" = {total_days:,} 个股票日")
    print(f"预先声明 {N_CONFIRMATORY} 个格子，Bonferroni p < {BONFERRONI:.5f}")
    print(f"单笔 {NOTIONAL:,.0f} 元，往返成本 {cost*100:.3f}%"
          f"（滑点 {args.slippage*100:.2f}%/边）")
    print("=" * 92)

    rows = []
    for direction in DIRECTIONS:
        rev = direction == "均值回归"
        for theta in THETA_GRID:
            for delta in DELTA_GRID:
                T = run_cell(panel, theta, delta, rev, cost)
                r = evaluate(T)
                r.update({"方向": direction, "θ": f"{theta*100:.1f}%",
                          "δ": f"{delta*100:.1f}%"})
                rows.append(r)
                print(f"  {direction} θ={theta*100:.1f}% δ={delta*100:.1f}% "
                      f"→ {r.get('笔数',0)} 笔", flush=True)

    R = pd.DataFrame(rows)
    cols = ["方向", "θ", "δ", "笔数", "日数", "毛均值", "净均值", "胜率",
            "日聚合t", "日聚合p", "朴素p"]
    R = R.reindex(columns=cols)
    R["通过"] = ((R["净均值"] > 0) & (R["日聚合p"] < BONFERRONI)
                 & (R["笔数"] >= MIN_TRADES)).map({True: "是", False: "否"})

    print("\n" + "=" * 92)
    print("确证性检验结果（主检验 = 日聚合 p）")
    print("=" * 92)
    fmt = {"毛均值": "{:+.4%}", "净均值": "{:+.4%}", "胜率": "{:.1%}"}
    disp = R.copy()
    for c, f in fmt.items():
        disp[c] = disp[c].map(lambda v: f.format(v) if pd.notna(v) else "-")
    for c in ("日聚合t", "日聚合p", "朴素p"):
        disp[c] = disp[c].map(lambda v: f"{v:+.3f}" if pd.notna(v) else "-")
    print(disp.to_string(index=False))

    npass = int((R["通过"] == "是").sum())
    print(f"\n通过 Bonferroni 的格子：{npass}/{N_CONFIRMATORY}")
    print("\n" + ("✅ 有格子通过 —— 但 42 天只是一个行情段，这是**假设**不是结论，"
                  "必须往前滚动验证" if npass else
                  "❌ 无一格通过 —— 按预先声明的失败判据，机械日内规则在此样本上不成立"))

    out = ROOT / "data" / "minute" / "intraday_t_result.csv"
    R.to_csv(out, index=False, encoding="utf-8-sig")
    print(f"\n已存：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
