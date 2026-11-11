"""股票池的幸存者偏差 —— 653 只的超额里有多少是"提前知道谁活到今天"。

## 要回答的问题

`pred_h10.pkl` 用的是 **653 只**的池子，固定 10 日调仓测出年化 +27.09%、
超额 +8.82%。但 cn_data_v3 全池是 **5,007 只**（min_bars≥500），
653 只大概率是按**今天**的指数成分选的。

> HANDBOOK 四点五E：预测明天用当前成分股没问题；拿它回测就是提前知道
> 「谁能活到今天」。

同一套流程在两个池子上各跑一遍，**差额就是这个偏差的规模**。

## 预先声明的判据（跑之前定）

    全池超额 < 3%  → 653 只的结果是幸存者偏差造出来的，前面那张表作废
    全池超额 ≥ 3%  → 偏差存在但没吃掉全部，效应值得进一步验证

## 口径

  · 两臂完全同构：同样的 h=10 标签、同样的隔离带、同样的固定 10 日调仓、
    同样的前 50 只等权、同样的 0.15% 往返成本
  · **基准是各自池子的等权**（不是沪深300）—— 比的是选股，不是选池子
  · 仍是单一测试段（2024-07 ~ 2026-08），不是确证性检验

用法:
    py -3.12 -m quant_orchestrator.research.universe_bias
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger
from . import alpha_model as am
from . import horizon_sweep as hs

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
QLIB_V3 = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v3")
HORIZON = 10
TOPN = 50
EVERY = 10
COST = 0.0015
TRADING_DAYS = 244
PASS_THRESHOLD = 0.03      # 预先声明：全池超额低于 3% 就判定为幸存者偏差


def train_predict(instruments: list[str], horizon: int = HORIZON) -> pd.Series:
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data.dataset import DatasetH

    seg = hs.embargo_segments(horizon)
    handler = am.build_handler(instruments, fit_end=seg["train"][1],
                               label_horizon=horizon)
    dataset = DatasetH(handler=handler, segments=seg)
    model = LGBModel(**am.LGB_PARAMS)
    model.fit(dataset)
    pred = model.predict(dataset, segment="test")
    if isinstance(pred, pd.DataFrame):
        pred = pred.iloc[:, 0]
    return pred.rename("score")


def simulate(S: pd.DataFrame, rets: pd.DataFrame, topn: int = TOPN,
             every: int = EVERY) -> dict:
    dates = [d for d in S.index if d in rets.index]
    held: set[str] = set()
    rr, tt = [], []
    for i, d in enumerate(dates):
        s = S.loc[d].dropna()
        if len(s) < topn * 2:
            continue
        if i % every == 0 or not held:
            new = set(s.sort_values(ascending=False).head(topn).index)
            changed = len(held ^ new) if held else len(new)
            tt.append(changed / max(len(new), 1) / 2 if held else 1.0)
            held = new
        else:
            tt.append(0.0)
        if i + 1 < len(dates) and held:
            r = rets.loc[dates[i + 1], list(held)].mean(skipna=True)
            rr.append((r if np.isfinite(r) else 0.0) - tt[-1] * COST)
    R = pd.Series(rr, dtype="float64")
    ann = float(R.mean() * TRADING_DAYS)
    vol = float(R.std() * np.sqrt(TRADING_DAYS))
    return {"年化收益": ann, "年化波动": vol, "IR": ann / vol if vol else np.nan,
            "年化换手": float(np.mean(tt) * TRADING_DAYS),
            "交易日": len(R)}


def run_arm(name: str, instruments: list[str]) -> dict:
    from qlib.data import D
    print(f"\n── {name}：{len(instruments)} 只，训练中 …", flush=True)
    pred = train_predict(instruments)
    S = pred.unstack(level="instrument")
    px = D.features(list(S.columns), ["$close"],
                    start_time="2024-06-01", end_time="2026-08-14")
    C = px["$close"].unstack(level="instrument")
    rets = C.pct_change(fill_method=None)
    common = [c for c in S.columns if c in rets.columns]
    S = S[common]

    r = simulate(S, rets)
    # 基准 = **本池**等权（比选股，不比选池子）
    seg = rets.loc[S.index.min():S.index.max(), common]
    bench = float(seg.mean(axis=1, skipna=True).mean() * TRADING_DAYS)
    r.update({"池": name, "只数": len(common), "等权基准": bench,
              "超额": r["年化收益"] - bench,
              "年化成本": r["年化换手"] * COST})
    print(f"   年化 {r['年化收益']:+.2%}  基准 {bench:+.2%}  "
          f"超额 {r['超额']:+.2%}  IR {r['IR']:+.3f}", flush=True)
    return r


def main() -> int:
    ap = argparse.ArgumentParser(description="股票池幸存者偏差对照")
    ap.add_argument("--full-n", type=int, default=0,
                    help="全池抽样上限（0=不抽样，用全部）")
    args = ap.parse_args()

    am.init_qlib(QLIB_V3)
    full = am.stock_universe(QLIB_V3, min_bars=500)
    old = pd.read_pickle(ROOT / "data" / "alpha_model" / "pred_h10.pkl")
    narrow = sorted(set(old.index.get_level_values("instrument").unique()) & set(full))

    if args.full_n and args.full_n < len(full):
        full = sorted(np.random.default_rng(23).choice(full, args.full_n, replace=False))

    print("=" * 90)
    print(f"股票池幸存者偏差对照 | h={HORIZON} | 前{TOPN}只等权 | 每{EVERY}日调仓")
    print(f"预先声明：全池超额 < {PASS_THRESHOLD:.0%} 判定为幸存者偏差，原结果作废")
    print("=" * 90)

    rows = []
    for name, uni in (("窄池(pred_h10 的 653 只)", narrow), (f"全池({len(full)} 只)", full)):
        try:
            rows.append(run_arm(name, uni))
        except MemoryError:
            print(f"   {name} 内存不足 —— 用 --full-n 抽样后重试")
        except Exception as exc:
            logger.exception("%s 失败", name)
            print(f"   {name} 失败: {str(exc)[:80]}")

    if len(rows) < 2:
        return 1
    R = pd.DataFrame(rows)[["池", "只数", "年化收益", "等权基准", "超额",
                            "年化波动", "IR", "年化换手", "年化成本"]]
    print("\n" + "=" * 90)
    disp = R.copy()
    for c in ("年化收益", "等权基准", "超额", "年化波动", "年化成本"):
        disp[c] = disp[c].map(lambda v: f"{v:+.2%}")
    disp["IR"] = disp["IR"].map(lambda v: f"{v:+.3f}")
    disp["年化换手"] = disp["年化换手"].map(lambda v: f"{v:.1f}x")
    print(disp.to_string(index=False))

    narrow_ex, full_ex = R.iloc[0]["超额"], R.iloc[1]["超额"]
    print(f"\n窄池超额 {narrow_ex:+.2%} → 全池超额 {full_ex:+.2%}"
          f"（衰减 {(1 - full_ex/narrow_ex)*100:.0f}%）" if narrow_ex else "")
    print("\n" + ("❌ 全池超额低于 3% —— 按预先声明的判据，窄池结果是幸存者偏差造出来的"
                  if full_ex < PASS_THRESHOLD else
                  "✅ 全池超额仍在 3% 以上 —— 偏差存在但没吃掉全部"))

    out = ROOT / "data" / "alpha_model" / "universe_bias.csv"
    R.to_csv(out, index=False, encoding="utf-8-sig")
    print(f"\n已存：{out}")
    print("\n注：仍是单一测试段，不是确证性检验。**已知残余偏差**：cn_data_v3 里")
    print("    没有已退市股票（新浪/东财都不提供），所以两臂都还带着这一层偏差。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
