"""日频推理链路：从最新行情 → 明日目标持仓.

这是研究和模拟盘之间缺失的那一段。之前 `alpha_model` / `walk_forward` 只在
历史区间上产出预测，没有「今天收盘后算出明天该持什么」的路径。

    数据增量更新 → 重建 handler(同训练期的归一化窗口) → 模型 predict
        → 统计风险模型 → 带约束 MVO → 目标权重 → 落盘/交给模拟盘

两个子命令:
    --train   用截至最近的数据训练**生产模型**并保存（模型本身不带数据，
              推理时按同样的 config 重建 handler，保证归一化一致）
    默认      加载已存模型，对最新交易日推理，输出目标权重

用法:
    py -3.12 -m quant_orchestrator.research.daily_infer --train --qlib-dir <数据目录>
    py -3.12 -m quant_orchestrator.research.daily_infer --qlib-dir <数据目录>
    py -3.12 -m quant_orchestrator.research.daily_infer --date 2026-08-07   # 指定日期

⚠️ 产出的是**建议目标持仓**，不自动下单。模拟盘执行要显式再调 rebalance。
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger
from . import alpha_model as am
from .portfolio_opt import RiskProvider, solve_weights

logger = get_logger(__name__)

MODEL_DIR = am.ARTIFACT_DIR / "production"
# Alpha158 最长窗口 60 天。增量更新会把新纳入的指数成分股带进来，它们常常只有
# 几十根K线，特征全是噪声。训练和推理必须用同一个门槛，否则特征分布对不上。
MIN_BARS = 500
# 生产模型：留最后 VALID_MONTHS 个月做验证（早停用），其余全部训练
VALID_MONTHS = 6
# 标签往后看 2 天，训练/验证区间必须离最新日至少这么远，否则标签不完整
LABEL_LOOKAHEAD_DAYS = 5


def latest_trading_day(qlib_dir: Path) -> str:
    cal = (qlib_dir / "calendars" / "day.txt").read_text(encoding="utf-8").strip().splitlines()
    return cal[-1]


# --------------------------------------------------------------------------- #
# 训练生产模型
# --------------------------------------------------------------------------- #
def train_production(qlib_dir: Path, out_dir: Path = MODEL_DIR) -> dict:
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data import D
    from qlib.data.dataset import DatasetH

    instruments = am.stock_universe(qlib_dir, min_bars=MIN_BARS)
    cal = pd.DatetimeIndex(D.calendar())
    # 最后几天标签不完整，整体往前挪
    usable_end = cal[-1 - LABEL_LOOKAHEAD_DAYS]
    valid_start = usable_end - pd.DateOffset(months=VALID_MONTHS)
    train_start = am.SEGMENTS["train"][0]
    train_end = valid_start - pd.Timedelta(days=1)

    seg = {
        "train": [train_start, train_end.strftime("%Y-%m-%d")],
        "valid": [valid_start.strftime("%Y-%m-%d"), usable_end.strftime("%Y-%m-%d")],
    }
    logger.info("生产模型切分: train %s ~ %s | valid %s ~ %s",
                *seg["train"], *seg["valid"])

    handler = am.build_handler(instruments, start=train_start,
                               end=usable_end.strftime("%Y-%m-%d"),
                               fit_start=train_start, fit_end=seg["train"][1])
    # DatasetH 需要 test 段，这里给一个和 valid 相同的占位段
    dataset = DatasetH(handler=handler, segments={**seg, "test": seg["valid"]})

    model = LGBModel(**am.LGB_PARAMS)
    model.fit(dataset)

    meta = {
        "trained_at": datetime.now().isoformat(timespec="seconds"),
        "qlib_dir": str(qlib_dir),
        "segments": seg,
        "fit_start": train_start,
        "fit_end": seg["train"][1],
        "n_instruments": len(instruments),
        "min_bars": MIN_BARS,
        "data_end": latest_trading_day(qlib_dir),
        "lgb_params": am.LGB_PARAMS,
    }
    am.save_model(model, meta, out_dir)
    return meta


# --------------------------------------------------------------------------- #
# 推理
# --------------------------------------------------------------------------- #
def predict_scores(qlib_dir: Path, date: str, out_dir: Path = MODEL_DIR) -> pd.Series:
    """对 `date` 这一天出打分。handler 用与训练完全相同的 fit 窗口重建。"""
    from qlib.data.dataset import DatasetH
    from qlib.data.dataset.handler import DataHandlerLP

    model, meta = am.load_model(out_dir)
    instruments = am.stock_universe(qlib_dir, min_bars=MIN_BARS)

    # 特征要滚动窗口，往前多取一年
    feat_start = (pd.Timestamp(date) - pd.DateOffset(years=1)).strftime("%Y-%m-%d")
    handler = am.build_handler(instruments, start=feat_start, end=date,
                               fit_start=meta["fit_start"], fit_end=meta["fit_end"])
    dataset = DatasetH(handler=handler, segments={"infer": [date, date]})

    x = dataset.prepare("infer", col_set="feature", data_key=DataHandlerLP.DK_I)
    if x is None or x.empty:
        raise SystemExit(f"{date} 没有可用特征，检查数据是否更新到该日")

    scores = pd.Series(model.model.predict(x.values), index=x.index)
    scores = scores.droplevel("datetime") if "datetime" in scores.index.names else scores
    logger.info("%s 打分 %d 只  (模型训练于 %s，数据截至 %s)",
                date, len(scores), meta["trained_at"][:10], meta["data_end"])
    return scores.dropna()


def target_portfolio(qlib_dir: Path, date: str, scores: pd.Series,
                     current_weights: dict[str, float] | None = None,
                     max_weight: float = 0.05, lamb: float = 10.0,
                     turnover: float | None = 0.10) -> pd.Series:
    """打分 → 带约束 MVO → 目标权重。"""
    instruments = am.stock_universe(qlib_dir, min_bars=MIN_BARS)
    rp = RiskProvider(instruments, date, date, refresh_every=1)
    snap = rp.get(date)
    if snap is None:
        raise SystemExit(f"{date} 无法估计风险模型（历史窗口不足？）")
    F, cov_b, var_u, risk_univ = snap

    common = [s for s in risk_univ if s in scores.index]
    if len(common) < 50:
        raise SystemExit(f"可用票只有 {len(common)} 只，太少")
    pos = [risk_univ.index(s) for s in common]

    r = scores.reindex(common).values.astype(float)
    r = (r - r.mean()) / (r.std() + 1e-12)

    w0 = None
    if current_weights:
        w0 = np.array([current_weights.get(s, 0.0) for s in common], dtype=float)
        tot = w0.sum()
        w0 = w0 / tot if tot > 1e-9 else None

    w = solve_weights(r, F[pos], cov_b, var_u[pos], w0, max_weight, lamb, turnover)
    if w is None:
        raise SystemExit("优化器求解失败")
    out = pd.Series(w, index=common)
    return out[out > 1e-4].sort_values(ascending=False)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description="日频推理：最新行情 → 目标持仓")
    ap.add_argument("--qlib-dir", type=Path, default=am.DEFAULT_QLIB_DIR)
    ap.add_argument("--train", action="store_true", help="重训生产模型并保存")
    ap.add_argument("--date", type=str, default=None, help="推理日期，默认最新交易日")
    ap.add_argument("--model-dir", type=Path, default=MODEL_DIR)
    ap.add_argument("--max-weight", type=float, default=0.05)
    ap.add_argument("--lamb", type=float, default=10.0)
    ap.add_argument("--turnover", type=float, default=0.10)
    ap.add_argument("--out", type=Path, default=am.ARTIFACT_DIR / "target_weights.json")
    args = ap.parse_args()

    am.init_qlib(args.qlib_dir)

    from quant_orchestrator.scripts.check_qlib_data import check

    rep = check(args.qlib_dir)
    if rep.get("errors"):
        for e in rep["errors"]:
            logger.error(e)
        raise SystemExit("数据自检未通过，拒绝推理。")

    if args.train:
        meta = train_production(args.qlib_dir, args.model_dir)
        print(f"\n✅ 生产模型已训练并保存到 {args.model_dir}")
        print(f"   训练段 {meta['segments']['train'][0]} ~ {meta['segments']['train'][1]}")
        print(f"   验证段 {meta['segments']['valid'][0]} ~ {meta['segments']['valid'][1]}")
        print(f"   universe {meta['n_instruments']} 只，数据截至 {meta['data_end']}")
        return 0

    if not (args.model_dir / "model.pkl").exists():
        raise SystemExit(f"没有生产模型，先跑 --train（{args.model_dir}）")

    date = args.date or latest_trading_day(args.qlib_dir)
    scores = predict_scores(args.qlib_dir, date, args.model_dir)

    from ..paper.account import PaperAccount
    from ..adapters.tencent_spot import get_tencent_spots

    from ..adapters.qlib_service import _to_qlib_symbol

    acct = PaperAccount()
    cur_w: dict[str, float] = {}
    positions = acct.positions
    if positions:
        spots = get_tencent_spots(list(positions))
        # 用实时价折市值算当前权重；取不到报价就退回成本价（只影响 w0 起点）
        pv = {sym: p["shares"] * ((spots.get(sym) or {}).get("最新价") or p["avg_cost"])
              for sym, p in positions.items()}
        total = sum(pv.values())
        if total > 0:
            # 模拟盘用 6 位代码，qlib 用 SH/SZ 前缀，这里对齐
            cur_w = {_to_qlib_symbol(s): v / total for s, v in pv.items()}

    w = target_portfolio(args.qlib_dir, date, scores, cur_w or None,
                         args.max_weight, args.lamb, args.turnover)

    print(f"\n{'='*60}")
    print(f"目标持仓建议  信号日 {date}  （执行日为下一交易日）")
    print(f"{'='*60}")
    print(f"持仓 {len(w)} 只，权重和 {w.sum():.4f}，最大单票 {w.max():.2%}")
    print(f"\n{'代码':<10}{'权重':>9}   {'当前权重':>9}")
    for sym, v in w.head(25).items():
        print(f"{sym:<10}{v:>9.2%}   {cur_w.get(sym, 0):>9.2%}")
    if len(w) > 25:
        print(f"... 其余 {len(w)-25} 只")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({
        "signal_date": date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "params": {"max_weight": args.max_weight, "lamb": args.lamb, "turnover": args.turnover},
        "current_weights": cur_w,
        "target_weights": {k: round(float(v), 6) for k, v in w.items()},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已存: {args.out}")
    print("⚠️ 这是建议，不自动下单。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
