"""资金前沿 —— 这套策略需要多少本金才算得过来账。

## 为什么做这个

`IR = TC × IC × √宽度 − 成本/波动`。四项里三项都已经动过手了：

    IC    试过 3 个 AI 方向（新闻、龙虎榜、分钟动量），0/3 跑赢因子基线
    TC    修了组合单位 bug，0.128 → 0.563
    成本  标签周期从 1 日拉到 10 日，年化成本 26% → 3.0%

**只有宽度一项从来没被碰过**，因为 `TOPN=50` 被当成了自然常数。它不是 ——
它是一手约束下 15 万本金的物理上限：A 股最小买入单位 100 股，中位价的票
一手就要上千元，15 万分到每只票 3 手只够买 40 只。

而成本又是资金的函数（5 元最低佣金），所以**资金同时卡住宽度和成本两项**。
这个模块把两者一起量出来：给定本金，最优持仓数是多少，净 IR 是多少，
以及要多少年才能把它和"零"分开。

## 口径

  · IC / 信号自相关 / 单次换手 全部读 `horizon_sweep.json` 的**实测值**，
    这里不重新训练，也不碰任何数据 —— 换成本模型不需要重跑模型。
  · 成本从 `paper.fees` 取，含双边滑点（纸上交易实际在用的口径）。
  · 一手市值的中位数从本地日线 CSV 的最后一根 K 线实测，缓存到
    `data/lot_value.json`。

**这是刻画，不是假设检验。** 净 IR 的绝对值叠了三层估计，不可当预测用；
可信的是「资金 → 可行持仓数 → 成本」这条链，它是直接测量 + 算术。

## 要多少年才能验证

t = IR × √年数，所以 95% 置信下把策略和零分开需要 `(1.96/IR)²` 年。
**这一列往往比净 IR 本身更有决定性** —— 一个净 IR 0.5 的策略要 15 年才
能证明自己不是运气，那它在实践中就是不可用的，无论点估计多好看。

用法:
    py -3.12 -m quant_orchestrator.research.capital_frontier
    py -3.12 -m quant_orchestrator.research.capital_frontier --capitals 150000,1000000
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger
from ..paper import fees
from . import horizon_sweep as hs

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
SWEEP_JSON = ROOT / "data" / "alpha_model" / "horizon_sweep.json"
LOT_CACHE = ROOT / "data" / "lot_value.json"
CSV_DIR = ROOT / "data" / "qlib_csv_v4"

CAPITALS = (150_000, 300_000, 500_000, 1_000_000, 3_000_000)
MIN_LOTS = 3               # 每只票至少 3 手，否则权重由价格而非打分决定
TOPN_GRID = (10, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 300)
CONFIDENCE_Z = 1.96        # 双边 95%

# A 股代码前缀 —— 用来把指数和 B 股从价格分布里剔掉
_STOCK = re.compile(r"^(sh(60|68[89])|sz(00|30[012])|bj(43|83|87|92))\d+\.csv$")


def years_to_significance(ir: float, z: float = CONFIDENCE_Z) -> float:
    """t = IR×√年 → 把策略和零分开需要的年数。IR ≤ 0 时永远分不开。"""
    if ir <= 0:
        return float("inf")
    return float((z / ir) ** 2)


def _last_close(path: Path) -> float | None:
    """只读文件尾部 —— 5000 多个 CSV，全量 parse 要几分钟。"""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 400))
            tail = fh.read().decode("utf-8", "replace").splitlines()
        for line in reversed(tail):
            parts = line.split(",")
            if len(parts) >= 6:
                try:
                    return float(parts[5])        # close
                except ValueError:
                    continue
    except OSError:
        return None
    return None


def measure_lot_value(csv_dir: Path = CSV_DIR, cache: Path | None = LOT_CACHE,
                      refresh: bool = False) -> dict:
    """实测一手市值的分布。中位数就是「每只票的最小下注额」。"""
    if cache and cache.exists() and not refresh:
        return json.loads(cache.read_text("utf-8"))
    if not csv_dir.exists():
        raise FileNotFoundError(f"没有日线 CSV：{csv_dir}")

    px = []
    for name in os.listdir(csv_dir):
        if not _STOCK.match(name.lower()):
            continue
        c = _last_close(csv_dir / name)
        if c and c > 0:
            px.append(c)
    if len(px) < 100:
        raise ValueError(f"只取到 {len(px)} 个价格，数据不对")

    a = np.asarray(px)
    qs = [10, 25, 50, 75, 90]
    out = {"只数": len(a),
           "价格分位": {str(q): float(np.percentile(a, q)) for q in qs},
           "一手市值中位数": float(np.median(a) * fees.LOT_SIZE)}
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    return out


def load_measured() -> pd.DataFrame:
    """读实测的 IC / 自相关 / 换手。**不含成本** —— 成本在这里重算。"""
    if not SWEEP_JSON.exists():
        raise FileNotFoundError(f"先跑 horizon_sweep：{SWEEP_JSON}")
    R = pd.DataFrame(json.loads(SWEEP_JSON.read_text("utf-8")))
    need = ["horizon", "RankIC", "信号自相关", "单次换手"]
    missing = [c for c in need if c not in R.columns]
    if missing:
        raise ValueError(f"horizon_sweep.json 缺列 {missing}")
    return R[need].dropna().sort_values("horizon").reset_index(drop=True)


def best_topn(row: pd.Series, capital: float, cap_names: int) -> dict:
    """在一手约束允许的持仓数里挑净 IR 最高的那个。

    持仓数多 → 宽度大（毛 IR 高）但单笔小（成本高）。这是个真实的取舍，
    不是单调的，所以要扫而不是取上限。
    """
    h = int(row["horizon"])
    turn, ac, ic = float(row["单次换手"]), float(row["信号自相关"]), float(row["RankIC"])
    rebal = hs.TRADING_DAYS / max(h, 1)

    best = None
    for n in TOPN_GRID:
        if n > cap_names:
            continue
        cost = fees.round_trip_pct(capital / n)
        annual_cost = turn * rebal * cost
        r = hs.implied_ir(ic, ac, turn, h, annual_cost, topn=n)
        rec = {"horizon": h, "持仓数": n, "单笔金额": capital / n,
               "往返成本": cost, "年化成本": annual_cost,
               "净IR": r["净IR"], "毛IR": r["毛IR"], "TC": r["TC"],
               "成本拖累": r["成本拖累"],
               "需要年数": years_to_significance(r["净IR"])}
        if best is None or rec["净IR"] > best["净IR"]:
            best = rec
    return best or {"horizon": h, "持仓数": 0, "净IR": float("nan")}


def frontier(capitals=CAPITALS, min_lots: int = MIN_LOTS,
             lot: dict | None = None) -> pd.DataFrame:
    lot = lot or measure_lot_value()
    lv = lot["一手市值中位数"]
    M = load_measured()
    rows = []
    for cap in capitals:
        cap_names = fees.max_names(cap, lv, min_lots)
        for _, row in M.iterrows():
            rec = best_topn(row, cap, cap_names)
            rec.update({"本金": cap, "可行持仓上限": cap_names})
            rows.append(rec)
    return pd.DataFrame(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description="资金前沿")
    ap.add_argument("--capitals", type=str,
                    default=",".join(str(c) for c in CAPITALS))
    ap.add_argument("--min-lots", type=int, default=MIN_LOTS)
    ap.add_argument("--refresh-lot", action="store_true",
                    help="重新实测一手市值分布（默认用缓存）")
    args = ap.parse_args()

    lot = measure_lot_value(refresh=args.refresh_lot)
    pct = lot["价格分位"]
    print("=" * 96)
    print(f"一手市值实测（{lot['只数']} 只，本地日线最后一根 K 线）")
    print("=" * 96)
    print("  价格分位  " + "  ".join(f"{q}% {pct[q]:.2f}元" for q in ("10", "25", "50", "75", "90")))
    print(f"  中位一手市值 {lot['一手市值中位数']:,.0f} 元"
          f"  = 每只票的最小下注额（×{args.min_lots} 手才算有调整余度）")
    print(f"  最低佣金在单笔 {fees.floor_binds_below():,.0f} 元以下开始咬人")

    caps = [int(x) for x in args.capitals.split(",")]
    F = frontier(caps, args.min_lots, lot)

    print("\n" + "=" * 96)
    print("资金前沿（刻画，不是假设检验；全部报告，不挑最好的）")
    print("=" * 96)
    for cap in caps:
        sub = F[F["本金"] == cap]
        names = int(sub["可行持仓上限"].iloc[0])
        print(f"\n本金 {cap:>9,.0f} 元 | 一手约束下最多 {names} 只")
        print(f"  {'h':>3} {'持仓':>5} {'单笔':>9} {'往返':>7} {'年成本':>7} "
              f"{'TC':>6} {'毛IR':>7} {'净IR':>7} {'验证年数':>9}")
        for _, r in sub.iterrows():
            if not np.isfinite(r["净IR"]):
                print(f"  {int(r['horizon']):>3}  —— 资金不足，装不下最小持仓数")
                continue
            yr = r["需要年数"]
            yrs = "永远" if not np.isfinite(yr) else f"{yr:.1f}年"
            print(f"  {int(r['horizon']):>3} {int(r['持仓数']):>5} "
                  f"{r['单笔金额']:>9,.0f} {r['往返成本']*100:>6.3f}% "
                  f"{r['年化成本']*100:>6.2f}% {r['TC']:>6.3f} "
                  f"{r['毛IR']:>+7.3f} {r['净IR']:>+7.3f} {yrs:>9}")

    out = ROOT / "data" / "alpha_model" / "capital_frontier.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(F.to_json(orient="records", force_ascii=False), "utf-8")
    print(f"\n已存：{out}")
    print("\n注：IC/自相关/换手 是 horizon_sweep 的实测值，这里只换成本模型，")
    print("    没有重新训练、没有碰任何数据。净 IR 仍叠了三层估计，看排序不看绝对值。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
