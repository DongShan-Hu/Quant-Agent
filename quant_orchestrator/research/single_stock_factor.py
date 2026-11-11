"""Single-stock, five-trading-day, out-of-sample factor diagnostic.

This module deliberately does *not* search a factor zoo.  It evaluates a small,
pre-declared feature set with an expanding walk-forward ridge model.  The target
is next-period excess return versus a benchmark, measured from the first open
after one signal to the first open after the next signal.  Signals are sampled
every five trading days so labels do not overlap.

It is a research diagnostic, not an order generator.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TARGET = ROOT / "data" / "qlib_csv_v3" / "sz002555.csv"
DEFAULT_BENCHMARK = ROOT / "data" / "qlib_csv_v3" / "sh000300.csv"
DEFAULT_PE = ROOT / "data" / "fundamental" / "市盈率(TTM)" / "002555.pkl"
DEFAULT_PB = ROOT / "data" / "fundamental" / "市净率" / "002555.pkl"
DEFAULT_OUTPUT = ROOT / "reports" / "single_stock" / "002555"

FEATURES = (
    "excess_momentum_20d",
    "trend_gap_60d",
    "volatility_ratio_20d",
    "volume_ratio_5_20d",
    "earnings_yield",
    "book_to_price",
    "benchmark_momentum_60d",
)


@dataclass(frozen=True)
class Protocol:
    # 2024-04 is warm-up only.  Training/evaluation starts in 2024-08, so the
    # outcome sample is limited to the latest two years as requested.
    data_start: str = "2024-04-01"
    analysis_start: str = "2024-08-01"
    oos_start: str = "2025-08-01"
    sampling_trading_days: int = 5
    sampling_offset: int = 0
    min_train_periods: int = 40
    annual_periods: int = 52
    ridge_alpha: float = 20.0
    switch_band: float = 0.003
    switch_cost: float = 0.003
    bootstrap_samples: int = 5_000
    bootstrap_block_periods: int = 4
    random_seed: int = 37


def _load_prices(path: Path, start: str) -> pd.DataFrame:
    frame = pd.read_csv(path, parse_dates=["date"]).sort_values("date")
    required = {"date", "open", "high", "low", "close", "volume"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"{path} missing columns: {sorted(missing)}")
    if frame["date"].duplicated().any():
        raise ValueError(f"{path} has duplicate dates")
    frame = frame.loc[frame["date"] >= pd.Timestamp(start)].set_index("date")
    numeric = ["open", "high", "low", "close", "volume"]
    if frame[numeric].isna().any().any() or (frame[numeric] <= 0).any().any():
        raise ValueError(f"{path} contains missing or non-positive OHLCV")
    return frame[numeric].astype(float)


def _valuation_series(path: Path, start: str) -> pd.Series:
    series = pd.read_pickle(path)
    if not isinstance(series, pd.Series):
        raise TypeError(f"{path} must contain a pandas Series")
    series = pd.to_numeric(series, errors="coerce")
    series.index = pd.to_datetime(series.index)
    series = series.sort_index()
    series = series.loc[series.index >= pd.Timestamp(start)]
    series = series[~series.index.duplicated(keep="last")]
    series = series.where(series > 0).dropna()

    return series


def _asof_values(values: pd.Series, dates: pd.DatetimeIndex) -> pd.Series:
    left = pd.DataFrame({"date": dates}).sort_values("date")
    right = values.rename("value").reset_index()
    right.columns = ["date", "value"]
    merged = pd.merge_asof(
        left,
        right.sort_values("date"),
        on="date",
        direction="backward",
        tolerance=pd.Timedelta(days=45),
    )
    return pd.Series(merged["value"].to_numpy(), index=dates)


def build_dataset(
    target_path: Path = DEFAULT_TARGET,
    benchmark_path: Path = DEFAULT_BENCHMARK,
    pe_path: Path = DEFAULT_PE,
    pb_path: Path = DEFAULT_PB,
    protocol: Protocol = Protocol(),
) -> pd.DataFrame:
    stock = _load_prices(target_path, protocol.data_start)
    benchmark = _load_prices(benchmark_path, protocol.data_start)
    common = stock.index.intersection(benchmark.index)
    if len(common) < 500:
        raise ValueError("fewer than 500 common trading days")
    stock = stock.loc[common]
    benchmark = benchmark.loc[common]

    stock_ret = stock["close"].pct_change()
    bench_ret = benchmark["close"].pct_change()
    daily = pd.DataFrame(index=common)
    daily["excess_momentum_20d"] = stock["close"].pct_change(20) - benchmark["close"].pct_change(20)
    daily["trend_gap_60d"] = stock["close"] / stock["close"].rolling(60).mean() - 1.0
    daily["volatility_ratio_20d"] = (
        stock_ret.rolling(20).std() / bench_ret.rolling(20).std().replace(0, np.nan)
    )
    daily["volume_ratio_5_20d"] = np.log(
        stock["volume"].rolling(5).mean() / stock["volume"].rolling(20).mean()
    )
    daily["benchmark_momentum_60d"] = benchmark["close"].pct_change(60)

    pe = _valuation_series(pe_path, protocol.data_start)
    pb = _valuation_series(pb_path, protocol.data_start)
    # Valuation observations are lagged by one trading day.  This is
    # conservative when the source's exact intraday publication time is absent.
    daily["earnings_yield"] = 1.0 / _asof_values(pe, common).shift(1)
    daily["book_to_price"] = 1.0 / _asof_values(pb, common).shift(1)

    eligible = np.flatnonzero(common >= pd.Timestamp(protocol.analysis_start))
    if len(eligible) < protocol.sampling_trading_days * 20:
        raise ValueError("fewer than 20 non-overlapping samples in analysis window")
    # Anchor fixed non-overlapping trading-day blocks at the requested start.
    if not 0 <= protocol.sampling_offset < protocol.sampling_trading_days:
        raise ValueError("sampling_offset must be inside one sampling block")
    first_signal = protocol.sampling_trading_days - 1 + protocol.sampling_offset
    signal_locs = eligible[first_signal :: protocol.sampling_trading_days]
    signal_locs = signal_locs[signal_locs + 1 < len(common)]
    signal_dates = common[signal_locs]
    sampled = daily.loc[signal_dates, list(FEATURES)].copy()
    sampled.index.name = "signal_date"

    locs = common.get_indexer(signal_dates)
    if (locs < 0).any():
        raise ValueError("cannot locate next-open execution dates")
    entry_dates = common[locs + 1]
    sampled["entry_date"] = entry_dates
    sampled["stock_entry_open"] = stock.loc[entry_dates, "open"].to_numpy()
    sampled["benchmark_entry_open"] = benchmark.loc[entry_dates, "open"].to_numpy()
    sampled["exit_date"] = sampled["entry_date"].shift(-1)
    sampled["stock_return"] = sampled["stock_entry_open"].shift(-1) / sampled["stock_entry_open"] - 1.0
    sampled["benchmark_return"] = (
        sampled["benchmark_entry_open"].shift(-1) / sampled["benchmark_entry_open"] - 1.0
    )
    sampled["target_excess_return"] = sampled["stock_return"] - sampled["benchmark_return"]
    return sampled


def _walk_forward(dataset: pd.DataFrame, protocol: Protocol) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows: list[dict] = []
    coefficients: list[dict] = []
    labeled = dataset.dropna(subset=[*FEATURES, "target_excess_return", "exit_date"])

    for signal_date, test in labeled.loc[labeled.index >= protocol.oos_start].iterrows():
        train = labeled.loc[labeled["exit_date"] <= signal_date]
        if len(train) < protocol.min_train_periods:
            continue
        x_train = train.loc[:, FEATURES].to_numpy(float)
        y_train = train["target_excess_return"].to_numpy(float)
        scaler = StandardScaler().fit(x_train)
        model = Ridge(alpha=protocol.ridge_alpha).fit(scaler.transform(x_train), y_train)
        prediction = float(model.predict(scaler.transform(test.loc[list(FEATURES)].to_numpy(float)[None, :]))[0])
        rows.append(
            {
                "signal_date": signal_date,
                "entry_date": test["entry_date"],
                "exit_date": test["exit_date"],
                "train_months": len(train),
                "prediction": prediction,
                "actual_excess_return": float(test["target_excess_return"]),
                "stock_return": float(test["stock_return"]),
                "benchmark_return": float(test["benchmark_return"]),
                **{name: float(test[name]) for name in FEATURES},
            }
        )
        coefficients.append(
            {"signal_date": signal_date, **dict(zip(FEATURES, model.coef_, strict=True))}
        )

    if not rows:
        raise ValueError("walk-forward produced no out-of-sample rows")
    predictions = pd.DataFrame(rows).set_index("signal_date")
    coefs = pd.DataFrame(coefficients).set_index("signal_date")
    return predictions, coefs


def _positions(predictions: pd.Series, band: float) -> pd.Series:
    current = "benchmark"
    result: list[str] = []
    for value in predictions:
        if current == "benchmark" and value > band:
            current = "stock"
        elif current == "stock" and value < -band:
            current = "benchmark"
        result.append(current)
    return pd.Series(result, index=predictions.index, name="position")


def _max_drawdown(returns: pd.Series) -> float:
    curve = (1.0 + returns.fillna(0.0)).cumprod()
    return float((curve / curve.cummax() - 1.0).min())


def _metrics(returns: pd.Series, annual_periods: int) -> dict[str, float]:
    clean = returns.dropna()
    if clean.empty:
        return {"cagr": float("nan"), "annualized_volatility": float("nan"), "sharpe": float("nan"), "max_drawdown": float("nan")}
    years = len(clean) / annual_periods
    total = float((1.0 + clean).prod())
    cagr = total ** (1.0 / years) - 1.0 if total > 0 else -1.0
    vol = float(clean.std(ddof=1) * np.sqrt(annual_periods))
    sharpe = float(clean.mean() / clean.std(ddof=1) * np.sqrt(annual_periods)) if clean.std(ddof=1) > 0 else float("nan")
    return {"cagr": cagr, "annualized_volatility": vol, "sharpe": sharpe, "max_drawdown": _max_drawdown(clean)}


def _block_bootstrap_pvalue(values: pd.Series, protocol: Protocol) -> float:
    data = values.dropna().to_numpy(float)
    n = len(data)
    block = min(protocol.bootstrap_block_periods, n)
    rng = np.random.default_rng(protocol.random_seed)
    means = np.empty(protocol.bootstrap_samples)
    starts_max = n - block + 1
    blocks_needed = int(np.ceil(n / block))
    for i in range(protocol.bootstrap_samples):
        starts = rng.integers(0, starts_max, size=blocks_needed)
        sample = np.concatenate([data[s : s + block] for s in starts])[:n]
        means[i] = sample.mean()
    return float((1 + np.count_nonzero(means <= 0.0)) / (protocol.bootstrap_samples + 1))


def evaluate(dataset: pd.DataFrame, protocol: Protocol = Protocol()) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    pred, coefs = _walk_forward(dataset, protocol)
    pred["position"] = _positions(pred["prediction"], protocol.switch_band)
    pred["switched"] = pred["position"].ne(pred["position"].shift(fill_value="benchmark"))
    pred["strategy_return_gross"] = np.where(
        pred["position"].eq("stock"), pred["stock_return"], pred["benchmark_return"]
    )
    pred["strategy_return_net"] = pred["strategy_return_gross"] - pred["switched"].astype(float) * protocol.switch_cost
    pred["strategy_excess_net"] = pred["strategy_return_net"] - pred["benchmark_return"]
    triple_cost_return = pred["strategy_return_gross"] - pred["switched"].astype(float) * protocol.switch_cost * 3.0
    triple_cost_excess = triple_cost_return - pred["benchmark_return"]

    # A transparent one-factor comparator: own 20-day excess momentum only.
    pred["momentum_position"] = _positions(pred["excess_momentum_20d"], protocol.switch_band)
    pred["momentum_switched"] = pred["momentum_position"].ne(
        pred["momentum_position"].shift(fill_value="benchmark")
    )
    pred["momentum_return_net"] = np.where(
        pred["momentum_position"].eq("stock"), pred["stock_return"], pred["benchmark_return"]
    ) - pred["momentum_switched"].astype(float) * protocol.switch_cost

    pearson = stats.pearsonr(pred["prediction"], pred["actual_excess_return"])
    spearman = stats.spearmanr(pred["prediction"], pred["actual_excess_return"])
    coefficient_summary = {
        name: {
            "mean": float(coefs[name].mean()),
            "mean_abs": float(coefs[name].abs().mean()),
            "positive_share": float((coefs[name] > 0).mean()),
        }
        for name in FEATURES
    }
    factor_diagnostics = {}
    for name in FEATURES:
        corr = stats.spearmanr(pred[name], pred["actual_excess_return"], nan_policy="omit")
        factor_diagnostics[name] = {
            "spearman": float(corr.statistic),
            "pvalue": float(corr.pvalue),
            "bonferroni_significant_5pct": bool(corr.pvalue < 0.05 / len(FEATURES)),
        }

    midpoint = pred.index[len(pred) // 2]
    first_half = pred.index < midpoint
    subperiods = {}
    for label, mask in (("first_half", first_half), ("second_half", ~first_half)):
        part = pred.loc[mask]
        subperiods[label] = {
            "periods": int(len(part)),
            "mean_strategy_excess_net": float(part["strategy_excess_net"].mean()),
            "prediction_spearman": float(stats.spearmanr(part["prediction"], part["actual_excess_return"]).statistic),
        }

    report = {
        "status": "research_only",
        "protocol": asdict(protocol),
        "features": list(FEATURES),
        "data": {
            "dataset_start": str(dataset.index.min().date()),
            "dataset_end": str(dataset.index.max().date()),
            "oos_start": str(pred.index.min().date()),
            "oos_end": str(pred.index.max().date()),
            "oos_non_overlapping_periods": int(len(pred)),
        },
        "predictive": {
            "pearson": float(pearson.statistic),
            "pearson_pvalue": float(pearson.pvalue),
            "spearman": float(spearman.statistic),
            "spearman_pvalue": float(spearman.pvalue),
            "direction_accuracy": float((np.sign(pred["prediction"]) == np.sign(pred["actual_excess_return"])).mean()),
        },
        "performance": {
            "strategy": _metrics(pred["strategy_return_net"], protocol.annual_periods),
            "always_stock": _metrics(pred["stock_return"], protocol.annual_periods),
            "always_benchmark": _metrics(pred["benchmark_return"], protocol.annual_periods),
            "momentum_comparator": _metrics(pred["momentum_return_net"], protocol.annual_periods),
            "strategy_triple_cost": _metrics(triple_cost_return, protocol.annual_periods),
            "switches": int(pred["switched"].sum()),
            "stock_periods": int(pred["position"].eq("stock").sum()),
            "mean_period_excess_net": float(pred["strategy_excess_net"].mean()),
            "block_bootstrap_one_sided_pvalue": _block_bootstrap_pvalue(pred["strategy_excess_net"], protocol),
            "triple_cost_mean_period_excess": float(triple_cost_excess.mean()),
            "triple_cost_block_bootstrap_one_sided_pvalue": _block_bootstrap_pvalue(triple_cost_excess, protocol),
        },
        "subperiods": subperiods,
        "factor_diagnostics": factor_diagnostics,
        "coefficient_summary": coefficient_summary,
    }
    return report, pred, coefs


def sampling_offset_robustness(
    target_path: Path,
    benchmark_path: Path,
    pe_path: Path,
    pb_path: Path,
    protocol: Protocol,
) -> list[dict]:
    """Repeat the frozen protocol for all possible five-day sample anchors."""
    rows = []
    for offset in range(protocol.sampling_trading_days):
        candidate = replace(protocol, sampling_offset=offset)
        dataset = build_dataset(target_path, benchmark_path, pe_path, pb_path, candidate)
        report, _, _ = evaluate(dataset, candidate)
        rows.append(
            {
                "sampling_offset": offset,
                "oos_periods": report["data"]["oos_non_overlapping_periods"],
                "prediction_spearman": report["predictive"]["spearman"],
                "direction_accuracy": report["predictive"]["direction_accuracy"],
                "strategy_cagr": report["performance"]["strategy"]["cagr"],
                "strategy_max_drawdown": report["performance"]["strategy"]["max_drawdown"],
                "mean_period_excess_net": report["performance"]["mean_period_excess_net"],
                "bootstrap_pvalue": report["performance"]["block_bootstrap_one_sided_pvalue"],
            }
        )
    return rows


def save_results(report: dict, predictions: pd.DataFrame, coefficients: pd.DataFrame, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    predictions.to_csv(output / "predictions.csv", encoding="utf-8-sig")
    coefficients.to_csv(output / "coefficients.csv", encoding="utf-8-sig")


def main() -> int:
    parser = argparse.ArgumentParser(description="Single-stock factor diagnostic")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET)
    parser.add_argument("--benchmark", type=Path, default=DEFAULT_BENCHMARK)
    parser.add_argument("--pe", type=Path, default=DEFAULT_PE)
    parser.add_argument("--pb", type=Path, default=DEFAULT_PB)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    protocol = Protocol()
    dataset = build_dataset(args.target, args.benchmark, args.pe, args.pb, protocol)
    report, predictions, coefficients = evaluate(dataset, protocol)
    report["sampling_offset_robustness"] = sampling_offset_robustness(
        args.target, args.benchmark, args.pe, args.pb, protocol
    )
    save_results(report, predictions, coefficients, args.output)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
