"""日线选股模型：Alpha158 + LightGBM，用来替掉 MA20 裸奔。

**动机**（不是为了炫技，是模拟盘数据逼出来的）：
128 个交易日 -10.56% vs 上证 -5.62%，夏普 -2.06，34 笔平仓胜率 5.9%，
平均盈 +925 / 平均亏 -5,279。那条净值曲线 100% 是 MA20 金叉死叉跑出来的
（646 条信号里 618 条 rule 模式），说明底仓策略是负 alpha。做T 建在这个底仓上，
再准也是给漏水的桶换水龙头。

**这个模块干什么**：用 qlib 的标准横截面工作流训一个预测模型，并在**同一
universe、同一时间段、同一撮合引擎**上跑 MA20 基线做对照。结论只认样本外
（test 段）的数字。

**诚实声明**：
  - universe 是「2020 年 CSI300 快照 ∪ 当前 CSI300」，仍有幸存者偏差
    （退市/被剔除且抓不到数据的票会掉出去），实盘表现会比回测差。
  - Alpha158 去掉了 VWAP 相关因子（数据源没有 $vwap 字段），
    实际用的是 Alpha158 的一个子集。
  - 交易成本按 A股设：买 0.05%、卖 0.15%（含印花税）、最低 5 元、涨跌停 ±9.5%。

用法:
    py -3.12 -m quant_orchestrator.research.alpha_model --qlib-dir <干净数据目录>
    py -3.12 -m quant_orchestrator.research.alpha_model --topk 30 --n-drop 3
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger

logger = get_logger(__name__)

# qlib 的回测会经过 workflow recorder，而新版 mlflow 默认拒绝 './mlruns' 文件后端
# 并直接抛异常。这里我们只是本地跑实验、不需要 tracking server，显式放行。
os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

DEFAULT_QLIB_DIR = Path(os.getenv("QLIB_CN_DATA", str(Path.home() / ".qlib" / "qlib_data" / "cn_data")))
BENCHMARK = "SH000300"
ARTIFACT_DIR = Path(__file__).resolve().parents[2] / "data" / "alpha_model"

# 样本外从 2024-07 开始：留约两年不参与任何训练/调参的数据
SEGMENTS = {
    "train": ("2018-01-01", "2023-06-30"),
    "valid": ("2023-07-01", "2024-06-30"),
    "test": ("2024-07-01", "2026-08-05"),
}

# qlib 官方 workflow_config_lightgbm_Alpha158.yaml 的超参，不自己乱调
LGB_PARAMS = {
    "loss": "mse",
    "colsample_bytree": 0.8879,
    "learning_rate": 0.2,
    "subsample": 0.8789,
    "lambda_l1": 205.6999,
    "lambda_l2": 580.9768,
    "max_depth": 8,
    "num_leaves": 210,
    "num_threads": max(1, (os.cpu_count() or 4)),
}

EXCHANGE_KWARGS = {
    "limit_threshold": 0.095,   # A股涨跌停
    "deal_price": "close",
    "open_cost": 0.0005,        # 买入 0.05%
    "close_cost": 0.0015,       # 卖出 0.15%（佣金+印花税）
    "min_cost": 5,
}


# --------------------------------------------------------------------------- #
# setup
# --------------------------------------------------------------------------- #
def init_qlib(qlib_dir: Path) -> None:
    import qlib
    from qlib.constant import REG_CN

    qlib.init(provider_uri=str(qlib_dir), region=REG_CN)
    logger.info("qlib initialised on %s", qlib_dir)


def _read_symbols(path: Path) -> set[str]:
    return {ln.split("\t")[0].strip().upper()
            for ln in path.read_text(encoding="utf-8").strip().splitlines() if ln.strip()}


def _bar_count(qlib_dir: Path, symbol: str, field: str = "close") -> int:
    """从 .bin 文件大小反推K线根数，不读数据（4 字节头 + 每根 4 字节）。"""
    f = qlib_dir / "features" / symbol.lower() / f"{field}.day.bin"
    return (f.stat().st_size - 4) // 4 if f.exists() else 0


def stock_universe(qlib_dir: Path, restrict_to: Path | None = None,
                   min_bars: int = 0) -> list[str]:
    """all.txt 里的股票，剔除基准指数（指数也在数据目录里，但不能当股票交易）。

    `restrict_to` 指向一个成分股名单文件时只保留交集。用它做**幸存者偏差证伪**：
    默认 universe 含「当前 CSI300 成分」，而「今天还在指数里」是回测期结束后才
    知道的信息，会把收益凭空抬高。传一份测试期开始之前就固定的名单（例如
    2020 年的 csi300.txt），结果才算数。
    """
    inst = qlib_dir / "instruments" / "all.txt"
    if not inst.exists():
        raise SystemExit(f"instruments/all.txt 不存在: {inst}")
    syms = []
    for sym in sorted(_read_symbols(inst)):
        code = sym[2:]
        if sym.startswith("SH") and code.startswith("000"):
            continue          # SH000300/000905/000001 = 指数
        if sym.startswith("SZ") and code.startswith("399"):
            continue          # 深证指数
        syms.append(sym)

    if restrict_to:
        allowed = _read_symbols(restrict_to)
        before = len(syms)
        syms = [s for s in syms if s in allowed]
        logger.info("universe 收缩到 %s: %d → %d 只", restrict_to.name, before, len(syms))
        if len(syms) < 50:
            raise SystemExit(f"收缩后只剩 {len(syms)} 只，样本太少，横截面模型没意义")

    if min_bars > 0:
        # Alpha158 最长窗口 60 天，历史太短的票特征全是噪声/NaN。
        # 增量更新会把新纳入成分股塞进来，它们往往只有几十根K线。
        before = len(syms)
        syms = [s for s in syms if _bar_count(qlib_dir, s) >= min_bars]
        if before != len(syms):
            logger.info("按历史长度过滤(≥%d根): %d → %d 只", min_bars, before, len(syms))

    logger.info("交易 universe: %d 只（已剔除指数）", len(syms))
    return syms


def label_expr(horizon: int) -> str:
    """N 日前瞻收益标签。horizon=1 就是 Alpha158 的默认标签。

    默认的 1 日标签是高换手的根源：模型每天都在重排序，实测日均换手 9.6%，
    逐股滑点因此吃掉约 5 个百分点年化。拉长预测周期能直接压低换手 ——
    这是唯一不需要新数据、只动一个变量就能对冲已测成本的杠杆。
    """
    return f"Ref($close, -{horizon + 1})/Ref($close, -1) - 1"


def build_handler(instruments: list[str], start: str | None = None, end: str | None = None,
                  fit_start: str | None = None, fit_end: str | None = None,
                  label_horizon: int = 1):
    """Alpha158，去掉 VWAP 系列因子（数据源没有 $vwap）。

    日期默认取 SEGMENTS；walk-forward 每折要用自己的窗口，所以做成可传入。
    `fit_*` 是归一化参数的拟合区间，必须只覆盖训练段，否则测试段的统计量会泄漏。
    `label_horizon` 拉长时，valid 与 test 之间的隔离带也必须同步加宽（调用方负责）。
    """
    from qlib.contrib.data.handler import Alpha158
    from qlib.contrib.data.loader import Alpha158DL

    _label = label_expr(label_horizon)

    class Alpha158NoVWAP(Alpha158):
        def get_feature_config(self):
            return Alpha158DL.get_feature_config({
                "kbar": {},
                "price": {"windows": [0], "feature": ["OPEN", "HIGH", "LOW"]},
                "rolling": {},
            })

        def get_label_config(self):
            return [_label], ["LABEL0"]

    return Alpha158NoVWAP(
        instruments=instruments,
        start_time=start or SEGMENTS["train"][0],
        end_time=end or SEGMENTS["test"][1],
        fit_start_time=fit_start or SEGMENTS["train"][0],
        fit_end_time=fit_end or SEGMENTS["train"][1],
    )


# --------------------------------------------------------------------------- #
# train / predict
# --------------------------------------------------------------------------- #
def train(qlib_dir: Path, restrict_to: Path | None = None):
    from qlib.contrib.model.gbdt import LGBModel
    from qlib.data.dataset import DatasetH

    handler = build_handler(stock_universe(qlib_dir, restrict_to))
    dataset = DatasetH(handler=handler, segments={k: list(v) for k, v in SEGMENTS.items()})

    n_feat = handler.fetch(col_set="feature").shape[1]
    logger.info("特征数 %d（原版 Alpha158 是 158，去掉 VWAP 系列后少若干）", n_feat)

    model = LGBModel(**LGB_PARAMS)
    logger.info("训练中: train=%s valid=%s", SEGMENTS["train"], SEGMENTS["valid"])
    model.fit(dataset)
    return model, dataset


def save_model(model, meta: dict, out_dir: Path) -> None:
    """存模型 + 复现 handler 所需的元信息。

    刻意**不存 handler/dataset**（里面带着整份特征矩阵，几百 MB，而且会把
    训练期数据一起带走）。推理时用同样的 config + 同样的 fit 窗口重建 handler，
    归一化参数就能完全一致 —— 代价是每天重算一次特征（约 1 分钟）。
    """
    import pickle

    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "model.pkl").open("wb") as fh:
        pickle.dump(model, fh)
    (out_dir / "model_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    logger.info("模型已存: %s", out_dir / "model.pkl")


def load_model(out_dir: Path):
    """返回 (model, meta)。"""
    import pickle

    with (out_dir / "model.pkl").open("rb") as fh:
        model = pickle.load(fh)
    meta = json.loads((out_dir / "model_meta.json").read_text(encoding="utf-8"))
    return model, meta


def predictions(model, dataset) -> pd.DataFrame:
    """样本外预测分数，index=(datetime, instrument)。"""
    pred = model.predict(dataset, segment="test")
    if isinstance(pred, pd.Series):
        pred = pred.to_frame("score")
    pred.columns = ["score"]
    return pred


# --------------------------------------------------------------------------- #
# evaluation
# --------------------------------------------------------------------------- #
def signal_metrics(pred: pd.DataFrame, dataset) -> dict:
    """IC / RankIC —— 模型有没有预测力，先看这个，回测好看但 IC 为 0 是过拟合。"""
    from qlib.data.dataset.handler import DataHandlerLP

    label = dataset.prepare("test", col_set="label", data_key=DataHandlerLP.DK_R)
    df = pd.concat([pred["score"], label.iloc[:, 0].rename("label")], axis=1).dropna()
    if df.empty:
        return {"error": "no overlapping prediction/label rows"}

    by_day = df.groupby(level="datetime")
    ic = by_day.apply(lambda x: x["score"].corr(x["label"]))
    rank_ic = by_day.apply(lambda x: x["score"].corr(x["label"], method="spearman"))
    ic, rank_ic = ic.dropna(), rank_ic.dropna()

    def _stats(s: pd.Series) -> tuple[float, float]:
        mean = float(s.mean())
        return mean, float(mean / (s.std() + 1e-12) * np.sqrt(252))

    ic_mean, icir = _stats(ic)
    ric_mean, ricir = _stats(rank_ic)
    return {
        "n_days": int(len(ic)),
        "ic": round(ic_mean, 4),
        "icir": round(icir, 3),
        "rank_ic": round(ric_mean, 4),
        "rank_icir": round(ricir, 3),
        "ic_positive_ratio": round(float((ic > 0).mean()), 3),
    }


def run_backtest(signal: pd.DataFrame, topk: int, n_drop: int, account: float = 1_000_000,
                 start: str | None = None, end: str | None = None,
                 exchange_kwargs: dict | None = None) -> dict:
    """同一撮合引擎跑任意 signal，保证模型和基线可比。

    `start`/`end`/`exchange_kwargs` 留给稳健性检验覆盖（分段、成本敏感度）。
    """
    from qlib.contrib.evaluate import backtest_daily, risk_analysis
    from qlib.data import D

    start = start or SEGMENTS["test"][0]
    end = end or SEGMENTS["test"][1]
    exchange_kwargs = exchange_kwargs or EXCHANGE_KWARGS
    # qlib 的撮合器要在 end_time 之后还能取到几天行情来成交，顶到日历末尾会 IndexError
    cal = D.calendar(start_time=start, end_time=SEGMENTS["test"][1])
    if cal is not None and len(cal) > 10 and end >= str(cal[-5].date()):
        end = str(cal[-5].date())

    strategy = {
        "class": "TopkDropoutStrategy",
        "module_path": "qlib.contrib.strategy.signal_strategy",
        "kwargs": {"signal": signal, "topk": topk, "n_drop": n_drop},
    }
    report, _positions = backtest_daily(
        start_time=start, end_time=end, strategy=strategy,
        account=account, benchmark=BENCHMARK, exchange_kwargs=exchange_kwargs,
    )
    if report is None or report.empty or "return" not in report:
        return {"error": "backtest returned nothing"}

    # ⚠️ qlib 的 report['return'] 是**毛收益**，不扣交易成本（实测：成本×0 与 ×1 的
    # return 连乘几乎相同，而 account 相差 21 个百分点）。净收益必须从 account 反算，
    # 否则所有指标都是税前的，成本敏感度检验也会得出「成本无所谓」的假结论。
    acc = report["account"].dropna()
    ret = (acc / acc.shift(1) - 1).dropna()
    bench = report["bench"].reindex(ret.index).dropna() if "bench" in report else pd.Series(dtype=float)
    excess = (ret - bench).dropna() if len(bench) else ret

    def _flat(res) -> dict:
        if isinstance(res, pd.DataFrame):
            col = res.iloc[:, 0]
            return {k: float(col.get(k, np.nan)) for k in
                    ("annualized_return", "information_ratio", "max_drawdown")}
        return {k: float(res.get(k, np.nan)) for k in
                ("annualized_return", "information_ratio", "max_drawdown")}

    abs_risk = _flat(risk_analysis(ret, freq="day", mode="product"))
    exc_risk = _flat(risk_analysis(excess, freq="day", mode="product"))

    cum = float((1 + ret).prod() - 1)
    bench_cum = float((1 + bench).prod() - 1) if len(bench) else None
    turnover = float(report["turnover"].mean()) if "turnover" in report else None
    cost = float(report["cost"].sum()) if "cost" in report else None

    return {
        "period": f"{start}..{end}",
        "trading_days": int(len(ret)),
        "cum_return": round(cum, 4),
        "bench_cum_return": round(bench_cum, 4) if bench_cum is not None else None,
        "excess_cum_return": round(cum - bench_cum, 4) if bench_cum is not None else None,
        "annual_return": round(abs_risk["annualized_return"], 4),
        "sharpe": round(abs_risk["information_ratio"], 3),
        "max_drawdown": round(abs_risk["max_drawdown"], 4),
        "excess_annual_return": round(exc_risk["annualized_return"], 4),
        "excess_ir": round(exc_risk["information_ratio"], 3),
        "excess_max_drawdown": round(exc_risk["max_drawdown"], 4),
        "avg_daily_turnover": round(turnover, 4) if turnover is not None else None,
        "total_cost_ratio": round(cost, 4) if cost is not None else None,
        "equity_curve": [
            {"date": str(ts.date()), "equity": round(float(v), 4)}
            for ts, v in (1 + ret).cumprod().items()
        ],
    }


# --------------------------------------------------------------------------- #
# MA20 baseline — 对照组，跑同一个撮合引擎
# --------------------------------------------------------------------------- #
def ma20_signal(instruments: list[str]) -> pd.DataFrame:
    """MA20 偏离度当打分：close/MA20 - 1。

    模拟盘里跑的是「金叉买/死叉卖」的事件规则；TopkDropout 需要连续打分，
    所以这里用同族的偏离度做代理。二者共享同一个假设——站上均线的会继续涨。
    """
    from qlib.data import D

    start, end = SEGMENTS["test"]
    df = D.features(
        instruments,
        ["$close/Mean($close, 20) - 1"],
        start_time=start, end_time=end,
    )
    if df is None or df.empty:
        return pd.DataFrame()
    df.columns = ["score"]
    return df.dropna()


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #
def _fmt(v, pct=False) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "—"
    return f"{v:+.2%}" if pct else f"{v:+.3f}"


def print_report(res: dict) -> None:
    print("\n" + "=" * 68)
    print(f"样本外区间: {SEGMENTS['test'][0]} → {SEGMENTS['test'][1]}   基准: {BENCHMARK}")
    print("=" * 68)

    ic = res.get("signal_metrics", {})
    if "error" not in ic:
        print(f"\n【预测力】IC {ic['ic']:+.4f}  ICIR {ic['icir']:+.2f}   "
              f"RankIC {ic['rank_ic']:+.4f}  RankICIR {ic['rank_icir']:+.2f}   "
              f"IC>0 天数占比 {ic['ic_positive_ratio']:.0%}  (n={ic['n_days']})")
        verdict = "有预测力" if ic["rank_ic"] > 0.02 else ("边缘" if ic["rank_ic"] > 0.01 else "基本无效")
        print(f"        判定: {verdict}（A股日频 RankIC>0.03 算不错，>0.05 很好）")

    rows = [("Alpha158+LGBM", res.get("model_backtest")),
            ("MA20 基线", res.get("ma20_backtest"))]
    print(f"\n【回测】(topk={res.get('topk')}, n_drop={res.get('n_drop')}, 含A股交易成本)")
    print(f"{'策略':<16}{'累计':>9}{'年化':>9}{'夏普':>8}{'最大回撤':>10}"
          f"{'超额年化':>10}{'超额IR':>8}{'日均换手':>9}")
    for name, bt in rows:
        if not bt or "error" in bt:
            print(f"{name:<16}  {(bt or {}).get('error', '未运行')}")
            continue
        print(f"{name:<16}{bt['cum_return']:>+9.2%}{bt['annual_return']:>+9.2%}"
              f"{bt['sharpe']:>8.2f}{bt['max_drawdown']:>+10.2%}"
              f"{bt['excess_annual_return']:>+10.2%}{bt['excess_ir']:>8.2f}"
              f"{(bt['avg_daily_turnover'] or 0):>9.2%}")
    bench = (res.get("model_backtest") or {}).get("bench_cum_return")
    if bench is not None:
        print(f"{'沪深300 买入持有':<15}{bench:>+9.2%}")
    print()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description="Alpha158+LightGBM 日线选股模型（对照 MA20）")
    ap.add_argument("--qlib-dir", type=Path, default=DEFAULT_QLIB_DIR)
    ap.add_argument("--topk", type=int, default=30, help="持仓只数")
    ap.add_argument("--n-drop", type=int, default=3, help="每日换掉几只")
    ap.add_argument("--account", type=float, default=1_000_000)
    ap.add_argument("--skip-baseline", action="store_true")
    ap.add_argument("--restrict-to", type=Path, default=None,
                    help="成分股名单文件；用测试期之前就固定的名单做幸存者偏差证伪")
    ap.add_argument("--out", type=Path, default=ARTIFACT_DIR)
    args = ap.parse_args()

    init_qlib(args.qlib_dir)

    from quant_orchestrator.scripts.check_qlib_data import check

    rep = check(args.qlib_dir)
    if rep.get("errors"):
        for e in rep["errors"]:
            logger.error(e)
        raise SystemExit("数据自检未通过，拒绝在损坏的数据上训练。"
                         "先跑 check_qlib_data 看详情。")

    model, dataset = train(args.qlib_dir, restrict_to=args.restrict_to)
    pred = predictions(model, dataset)
    logger.info("样本外预测 %d 行", len(pred))

    res: dict = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "qlib_dir": str(args.qlib_dir),
        "restrict_to": str(args.restrict_to) if args.restrict_to else None,
        "segments": SEGMENTS,
        "topk": args.topk,
        "n_drop": args.n_drop,
        "signal_metrics": signal_metrics(pred, dataset),
    }

    logger.info("回测模型信号…")
    res["model_backtest"] = run_backtest(pred, args.topk, args.n_drop, args.account)

    if not args.skip_baseline:
        logger.info("回测 MA20 基线…")
        base = ma20_signal(stock_universe(args.qlib_dir, args.restrict_to))
        res["ma20_backtest"] = (run_backtest(base, args.topk, args.n_drop, args.account)
                                if not base.empty else {"error": "no MA20 signal"})

    args.out.mkdir(parents=True, exist_ok=True)
    pred.to_pickle(args.out / "pred_test.pkl")
    slim = {k: v for k, v in res.items()}
    for key in ("model_backtest", "ma20_backtest"):
        if isinstance(slim.get(key), dict):
            slim[key] = {k: v for k, v in slim[key].items() if k != "equity_curve"}
    (args.out / "report.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    print_report(res)
    print(f"结果已存: {args.out/'report.json'} / {args.out/'pred_test.pkl'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
