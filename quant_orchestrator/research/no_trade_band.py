"""不交易带 vs 固定周期调仓 —— 同一个信号，只改执行方式。

## 要回答的问题

「全市场每天打分，买高分卖低分，但不频繁交易」内部是矛盾的：
每天重算就会每天想换。调和办法是**不交易带**（迟滞）：

    进入前 BUY_N 名才买入，跌出前 SELL_N 名才卖出，中间一律不动

对比基线是 `horizon_sweep` 里用的**固定周期调仓**（每 h 日重选前 N 名）。
两者用**同一份打分**，所以这是配对比较 —— 比任何绝对业绩数字都可靠。

## 为什么带可能更好

固定周期调仓有两个毛病：
  · 周期内不管跌成什么样都不动（反应慢）
  · 到期就重排，哪怕排名只动了一名也换（换手浪费）

不交易带反过来：大变化立刻响应，小噪声一律忽略。代价是持仓会「陈旧」——
带越宽，手里的票离当前最优越远。**这个权衡就是要量的东西。**

## 口径

  · 等权持仓，每日按收盘计算组合收益
  · 成本 0.15%/往返（限价单，与 intraday_t / horizon_sweep 同源）
  · 换手按当日买入+卖出的权重变动计
  · **不是假设检验**，是执行方式的工程对比；全部方案都报告

用法:
    py -3.12 -m quant_orchestrator.research.no_trade_band
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
QLIB_V3 = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v3")
COST_ROUND_TRIP = 0.0015
TRADING_DAYS = 244
HOLD_N = 50                      # 目标持仓数


def simulate(scores: pd.DataFrame, rets: pd.DataFrame, *,
             mode: str, hold_n: int = HOLD_N, sell_n: int | None = None,
             every: int = 1) -> dict:
    """逐日模拟。

    mode="fixed"：每 `every` 日重选前 hold_n 名。
    mode="band" ：每日打分，跌出前 sell_n 名才卖，空位由前 hold_n 名的新票补。
    """
    dates = [d for d in scores.index if d in rets.index]
    held: set[str] = set()
    daily_ret, daily_turn = [], []

    for i, d in enumerate(dates):
        s = scores.loc[d].dropna()
        if len(s) < hold_n * 2:
            continue
        order = s.sort_values(ascending=False)
        rank = pd.Series(np.arange(1, len(order) + 1), index=order.index)

        prev = set(held)
        if mode == "fixed":
            if i % every == 0 or not held:
                held = set(order.head(hold_n).index)
        else:
            # 跌出 sell_n 或已不在池子里 -> 卖
            keep = {c for c in held if c in rank.index and rank[c] <= sell_n}
            # 空位从前 hold_n 名里没持有的补上
            need = hold_n - len(keep)
            if need > 0:
                cand = [c for c in order.head(hold_n).index if c not in keep]
                keep |= set(cand[:need])
            held = keep

        if not held:
            continue
        # 换手：等权下，换掉 k 只 = 权重变动 2k/N（卖出+买入）
        changed = len(prev ^ held) if prev else len(held)
        turn = changed / max(len(held), 1) / 2 if prev else 1.0
        daily_turn.append(turn)

        if i + 1 < len(dates):
            nxt = dates[i + 1]
            r = rets.loc[nxt, list(held)].mean(skipna=True)
            daily_ret.append((r if np.isfinite(r) else 0.0) - turn * COST_ROUND_TRIP)

    R = pd.Series(daily_ret, dtype="float64")
    if R.empty:
        return {}
    ann_ret = float(R.mean() * TRADING_DAYS)
    ann_vol = float(R.std() * np.sqrt(TRADING_DAYS))
    ann_turn = float(np.mean(daily_turn) * TRADING_DAYS)
    return {"年化收益": ann_ret, "年化波动": ann_vol,
            "IR": ann_ret / ann_vol if ann_vol else np.nan,
            "年化换手": ann_turn, "年化成本": ann_turn * COST_ROUND_TRIP,
            "日均持仓": float(np.mean([len(held)])), "交易日": len(R)}


def main() -> int:
    ap = argparse.ArgumentParser(description="不交易带 vs 固定周期调仓")
    ap.add_argument("--pred", default="data/alpha_model/pred_h10.pkl")
    ap.add_argument("--hold-n", type=int, default=HOLD_N)
    args = ap.parse_args()

    import qlib
    from qlib.data import D
    qlib.init(provider_uri=str(QLIB_V3), region="cn",
              expression_cache=None, dataset_cache=None, kernels=1)

    pred = pd.read_pickle(ROOT / args.pred)
    if isinstance(pred, pd.DataFrame):
        pred = pred.iloc[:, 0]
    S = pred.unstack(level="instrument")
    syms = list(S.columns)
    px = D.features(syms, ["$close"], start_time="2024-06-01", end_time="2026-08-14")
    C = px["$close"].unstack(level="instrument")
    rets = C.pct_change(fill_method=None)
    # 打分里可能有价格数据缺失的票（退市/停牌），取交集 —— 不取的话
    # `rets.loc[日, 持仓]` 会 KeyError，而且真让它静默填 0 就是凭空造收益
    common = [c for c in S.columns if c in rets.columns]
    dropped = len(S.columns) - len(common)
    S = S[common]
    if dropped:
        print(f"⚠️ 打分中有 {dropped} 只在价格数据里缺失，已剔除")
    print(f"打分 {S.shape[0]} 天 × {S.shape[1]} 只 | 目标持仓 {args.hold_n}")
    print(f"成本 {COST_ROUND_TRIP*100:.2f}%/往返\n")

    rows = []
    for every in (1, 5, 10, 20):
        r = simulate(S, rets, mode="fixed", hold_n=args.hold_n, every=every)
        if r:
            r["方案"] = f"固定 {every} 日调仓"
            rows.append(r)
    for sell_n in (60, 100, 150, 200):
        r = simulate(S, rets, mode="band", hold_n=args.hold_n, sell_n=sell_n)
        if r:
            r["方案"] = f"不交易带 买前{args.hold_n}/卖出前{sell_n}"
            rows.append(r)

    R = pd.DataFrame(rows)[["方案", "年化收益", "年化波动", "IR",
                            "年化换手", "年化成本", "交易日"]]
    print("=" * 92)
    print("执行方式对比（同一份打分，配对比较）")
    print("=" * 92)
    disp = R.copy()
    for c in ("年化收益", "年化波动", "年化成本"):
        disp[c] = disp[c].map(lambda v: f"{v:+.2%}")
    disp["年化换手"] = disp["年化换手"].map(lambda v: f"{v:.1f}x")
    disp["IR"] = disp["IR"].map(lambda v: f"{v:+.3f}")
    print(disp.to_string(index=False))

    best = R.loc[R["IR"].idxmax()]
    print(f"\n  最高 IR：{best['方案']}  IR={best['IR']:+.3f}  "
          f"换手 {best['年化换手']:.1f}x  成本 {best['年化成本']:.2%}")
    print("\n  注：这是执行方式的工程对比，不是假设检验。")
    print("      绝对收益受这一个测试段影响很大，**可比的是同列之间的相对差异**。")

    out = ROOT / "data" / "alpha_model" / "no_trade_band.csv"
    R.to_csv(out, index=False, encoding="utf-8-sig")
    print(f"\n已存：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
