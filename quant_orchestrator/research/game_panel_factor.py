"""Hierarchical game-industry factor diagnostic for SZ002555.

The public layer is trained on nine peers and explicitly excludes the target.
The target layer learns a strongly shrunk correction from SZ002555's own past
residuals.  All labels are non-overlapping five-trading-day excess returns and
all walk-forward training rows must have an exit date no later than the signal
date being predicted.

The ten-stock universe is frozen from the publicly available top-ten index
holdings of the Game ETF (516010) at 2024-06-30, published before this study's
2024-08 analysis window.  This is a research diagnostic, not an order engine.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

from .single_stock_factor import (
    DEFAULT_BENCHMARK,
    DEFAULT_PB,
    DEFAULT_PE,
    ROOT,
    _asof_values,
    _block_bootstrap_pvalue,
    _load_prices,
    _max_drawdown,
    _metrics,
    _positions,
    _valuation_series,
)


TARGET = "002555"
UNIVERSE = {
    "300418": "昆仑万维",
    "002517": "恺英网络",
    "002602": "世纪华通",
    "002555": "三七互娱",
    "300002": "神州泰岳",
    "002558": "巨人网络",
    "300251": "光线传媒",
    "300315": "掌趣科技",
    "002624": "完美世界",
    "603444": "吉比特",
}
UNIVERSE_SOURCE = "Game ETF 516010 2024Q2 top-ten index holdings, as of 2024-06-30"

RAW_FEATURES = (
    "excess_return_5d",
    "excess_momentum_20d",
    "trend_gap_60d",
    "volatility_ratio_20d",
    "volume_ratio_5_20d",
    "benchmark_momentum_60d",
)
RANK_BASES = RAW_FEATURES[:-1]
RANK_FEATURES = tuple(f"peer_rank_{name}" for name in RANK_BASES)
COMMON_FEATURES = RAW_FEATURES + RANK_FEATURES
CORRECTION_FEATURES = (
    "excess_return_5d",
    "earnings_yield",
    "book_to_price",
)

DEFAULT_OUTPUT = ROOT / "reports" / "game_panel" / TARGET


@dataclass(frozen=True)
class PanelProtocol:
    data_start: str = "2024-04-01"
    analysis_start: str = "2024-08-01"
    oos_start: str = "2025-08-01"
    sampling_trading_days: int = 5
    sampling_offset: int = 0
    min_target_train_periods: int = 40
    min_common_train_rows: int = 300
    common_ridge_alpha: float = 20.0
    correction_ridge_alpha: float = 50.0
    correction_prior_periods: int = 104
    annual_periods: int = 52
    switch_band: float = 0.003
    switch_cost: float = 0.003
    bootstrap_samples: int = 5_000
    bootstrap_block_periods: int = 4
    random_seed: int = 37


def _price_path(code: str) -> Path:
    prefix = "sh" if code.startswith("6") else "sz"
    return ROOT / "data" / "qlib_csv_v3" / f"{prefix}{code}.csv"


def _signal_schedule(calendar: pd.DatetimeIndex, protocol: PanelProtocol) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    eligible = np.flatnonzero(calendar >= pd.Timestamp(protocol.analysis_start))
    if not 0 <= protocol.sampling_offset < protocol.sampling_trading_days:
        raise ValueError("sampling_offset must be inside one sampling block")
    first = protocol.sampling_trading_days - 1 + protocol.sampling_offset
    locs = eligible[first :: protocol.sampling_trading_days]
    locs = locs[locs + 1 < len(calendar)]
    if len(locs) < 80:
        raise ValueError("analysis window has fewer than 80 samples")
    return calendar[locs], calendar[locs + 1]


def _stock_sample(
    code: str,
    benchmark: pd.DataFrame,
    signal_dates: pd.DatetimeIndex,
    entry_dates: pd.DatetimeIndex,
    protocol: PanelProtocol,
) -> pd.DataFrame:
    stock = _load_prices(_price_path(code), protocol.data_start).reindex(benchmark.index)
    stock_ret = stock["close"].pct_change(fill_method=None)
    bench_ret = benchmark["close"].pct_change(fill_method=None)
    daily = pd.DataFrame(index=benchmark.index)
    daily["excess_return_5d"] = (
        stock["close"].pct_change(5, fill_method=None)
        - benchmark["close"].pct_change(5, fill_method=None)
    )
    daily["excess_momentum_20d"] = (
        stock["close"].pct_change(20, fill_method=None)
        - benchmark["close"].pct_change(20, fill_method=None)
    )
    daily["trend_gap_60d"] = stock["close"] / stock["close"].rolling(60).mean() - 1.0
    daily["volatility_ratio_20d"] = (
        stock_ret.rolling(20).std() / bench_ret.rolling(20).std().replace(0, np.nan)
    )
    daily["volume_ratio_5_20d"] = np.log(
        stock["volume"].rolling(5).mean() / stock["volume"].rolling(20).mean()
    )
    daily["benchmark_momentum_60d"] = benchmark["close"].pct_change(60, fill_method=None)

    sampled = daily.reindex(signal_dates).copy()
    sampled.index.name = "signal_date"
    sampled["entry_date"] = entry_dates
    sampled["stock_entry_open"] = stock["open"].reindex(entry_dates).to_numpy()
    sampled["benchmark_entry_open"] = benchmark["open"].reindex(entry_dates).to_numpy()
    sampled["exit_date"] = sampled["entry_date"].shift(-1)
    sampled["stock_return"] = sampled["stock_entry_open"].shift(-1) / sampled["stock_entry_open"] - 1.0
    sampled["benchmark_return"] = (
        sampled["benchmark_entry_open"].shift(-1) / sampled["benchmark_entry_open"] - 1.0
    )
    sampled["target_excess_return"] = sampled["stock_return"] - sampled["benchmark_return"]
    sampled["symbol"] = code
    sampled["name"] = UNIVERSE[code]
    return sampled


def build_panel(protocol: PanelProtocol = PanelProtocol()) -> pd.DataFrame:
    benchmark = _load_prices(DEFAULT_BENCHMARK, protocol.data_start)
    signal_dates, entry_dates = _signal_schedule(benchmark.index, protocol)
    frames = [
        _stock_sample(code, benchmark, signal_dates, entry_dates, protocol)
        for code in UNIVERSE
    ]
    panel = pd.concat(frames).reset_index().set_index(["signal_date", "symbol"]).sort_index()

    for name in RANK_BASES:
        panel[f"peer_rank_{name}"] = (
            panel.groupby(level="signal_date")[name].rank(method="average", pct=True) - 0.5
        )

    # Only the target correction receives target valuation features.  They are
    # lagged one trading day because the source does not carry an intraday
    # publication timestamp.
    pe = _valuation_series(DEFAULT_PE, protocol.data_start)
    pb = _valuation_series(DEFAULT_PB, protocol.data_start)
    daily_pe = _asof_values(pe, benchmark.index).shift(1)
    daily_pb = _asof_values(pb, benchmark.index).shift(1)
    panel["earnings_yield"] = np.nan
    panel["book_to_price"] = np.nan
    target_index = panel.index.get_level_values("symbol") == TARGET
    target_dates = panel.index.get_level_values("signal_date")[target_index]
    panel.loc[target_index, "earnings_yield"] = 1.0 / daily_pe.reindex(target_dates).to_numpy()
    panel.loc[target_index, "book_to_price"] = 1.0 / daily_pb.reindex(target_dates).to_numpy()
    return panel


def _fit_ridge(x: pd.DataFrame, y: pd.Series, alpha: float) -> tuple[SimpleImputer, StandardScaler, Ridge]:
    imputer = SimpleImputer(strategy="median")
    x_imputed = imputer.fit_transform(x)
    scaler = StandardScaler().fit(x_imputed)
    model = Ridge(alpha=alpha).fit(scaler.transform(x_imputed), y.to_numpy(float))
    return imputer, scaler, model


def _predict(models: tuple[SimpleImputer, StandardScaler, Ridge], x: pd.DataFrame) -> np.ndarray:
    imputer, scaler, model = models
    return model.predict(scaler.transform(imputer.transform(x)))


def correction_weight(n_periods: int, prior_periods: int) -> float:
    if n_periods < 0 or prior_periods <= 0:
        raise ValueError("period counts must be non-negative and prior positive")
    return n_periods / (n_periods + prior_periods)


def walk_forward(
    panel: pd.DataFrame,
    protocol: PanelProtocol = PanelProtocol(),
    excluded_peer: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    target = panel.xs(TARGET, level="symbol").dropna(
        subset=[*COMMON_FEATURES, *CORRECTION_FEATURES, "target_excess_return", "exit_date"]
    )
    test_rows = target.loc[target.index >= protocol.oos_start]
    predictions: list[dict] = []
    common_coefs: list[dict] = []
    correction_coefs: list[dict] = []

    for signal_date, test in test_rows.iterrows():
        known = panel.loc[panel["exit_date"] <= signal_date].dropna(
            subset=[*COMMON_FEATURES, "target_excess_return"]
        )
        peer_mask = known.index.get_level_values("symbol") != TARGET
        if excluded_peer:
            peer_mask &= known.index.get_level_values("symbol") != excluded_peer
        common_train = known.loc[peer_mask]
        target_train = known.loc[known.index.get_level_values("symbol") == TARGET]
        if len(common_train) < protocol.min_common_train_rows:
            continue
        if len(target_train) < protocol.min_target_train_periods:
            continue

        common_models = _fit_ridge(
            common_train.loc[:, COMMON_FEATURES],
            common_train["target_excess_return"],
            protocol.common_ridge_alpha,
        )
        common_prediction = float(
            _predict(common_models, test.loc[list(COMMON_FEATURES)].to_frame().T)[0]
        )
        target_common_prediction = _predict(
            common_models, target_train.loc[:, COMMON_FEATURES]
        )
        residual = target_train["target_excess_return"] - target_common_prediction
        correction_models = _fit_ridge(
            target_train.loc[:, CORRECTION_FEATURES],
            residual,
            protocol.correction_ridge_alpha,
        )
        raw_correction = float(
            _predict(correction_models, test.loc[list(CORRECTION_FEATURES)].to_frame().T)[0]
        )
        weight = correction_weight(len(target_train), protocol.correction_prior_periods)
        final_prediction = common_prediction + weight * raw_correction

        predictions.append(
            {
                "signal_date": signal_date,
                "entry_date": test["entry_date"],
                "exit_date": test["exit_date"],
                "common_train_rows": len(common_train),
                "target_train_periods": len(target_train),
                "correction_weight": weight,
                "common_prediction": common_prediction,
                "raw_target_correction": raw_correction,
                "prediction": final_prediction,
                "actual_excess_return": float(test["target_excess_return"]),
                "stock_return": float(test["stock_return"]),
                "benchmark_return": float(test["benchmark_return"]),
            }
        )
        common_coefs.append(
            {
                "signal_date": signal_date,
                **dict(zip(COMMON_FEATURES, common_models[2].coef_, strict=True)),
            }
        )
        correction_coefs.append(
            {
                "signal_date": signal_date,
                **dict(zip(CORRECTION_FEATURES, correction_models[2].coef_, strict=True)),
            }
        )

    if not predictions:
        raise ValueError("hierarchical walk-forward produced no out-of-sample predictions")
    return (
        pd.DataFrame(predictions).set_index("signal_date"),
        pd.DataFrame(common_coefs).set_index("signal_date"),
        pd.DataFrame(correction_coefs).set_index("signal_date"),
    )


def _strategy_columns(pred: pd.DataFrame, prediction_col: str, prefix: str, protocol: PanelProtocol) -> None:
    position_col = f"{prefix}_position"
    switched_col = f"{prefix}_switched"
    return_col = f"{prefix}_return_net"
    excess_col = f"{prefix}_excess_net"
    pred[position_col] = _positions(pred[prediction_col], protocol.switch_band)
    pred[switched_col] = pred[position_col].ne(pred[position_col].shift(fill_value="benchmark"))
    gross = np.where(pred[position_col].eq("stock"), pred["stock_return"], pred["benchmark_return"])
    pred[return_col] = gross - pred[switched_col].astype(float) * protocol.switch_cost
    pred[excess_col] = pred[return_col] - pred["benchmark_return"]


def evaluate(
    panel: pd.DataFrame,
    protocol: PanelProtocol = PanelProtocol(),
    excluded_peer: str | None = None,
) -> tuple[dict, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    pred, common_coefs, correction_coefs = walk_forward(panel, protocol, excluded_peer)
    _strategy_columns(pred, "prediction", "hierarchical", protocol)
    _strategy_columns(pred, "common_prediction", "common_only", protocol)

    triple_cost_return = (
        np.where(
            pred["hierarchical_position"].eq("stock"),
            pred["stock_return"],
            pred["benchmark_return"],
        )
        - pred["hierarchical_switched"].astype(float) * protocol.switch_cost * 3.0
    )
    triple_cost_excess = triple_cost_return - pred["benchmark_return"]

    predictive = {}
    for label, column in (("hierarchical", "prediction"), ("common_only", "common_prediction")):
        pearson = stats.pearsonr(pred[column], pred["actual_excess_return"])
        spearman = stats.spearmanr(pred[column], pred["actual_excess_return"])
        predictive[label] = {
            "pearson": float(pearson.statistic),
            "pearson_pvalue": float(pearson.pvalue),
            "spearman": float(spearman.statistic),
            "spearman_pvalue": float(spearman.pvalue),
            "direction_accuracy": float(
                (np.sign(pred[column]) == np.sign(pred["actual_excess_return"])).mean()
            ),
        }

    midpoint = pred.index[len(pred) // 2]
    subperiods = {}
    for label, mask in (("first_half", pred.index < midpoint), ("second_half", pred.index >= midpoint)):
        part = pred.loc[mask]
        subperiods[label] = {
            "periods": int(len(part)),
            "mean_hierarchical_excess_net": float(part["hierarchical_excess_net"].mean()),
            "prediction_spearman": float(
                stats.spearmanr(part["prediction"], part["actual_excess_return"]).statistic
            ),
        }

    report = {
        "status": "research_only",
        "target": TARGET,
        "universe": UNIVERSE,
        "universe_source": UNIVERSE_SOURCE,
        "excluded_peer": excluded_peer,
        "protocol": asdict(protocol),
        "features": {
            "common": list(COMMON_FEATURES),
            "target_correction": list(CORRECTION_FEATURES),
        },
        "data": {
            "panel_rows": int(len(panel)),
            "oos_start": str(pred.index.min().date()),
            "oos_end": str(pred.index.max().date()),
            "oos_non_overlapping_periods": int(len(pred)),
        },
        "predictive": predictive,
        "performance": {
            "hierarchical": _metrics(pred["hierarchical_return_net"], protocol.annual_periods),
            "common_only": _metrics(pred["common_only_return_net"], protocol.annual_periods),
            "always_stock": _metrics(pred["stock_return"], protocol.annual_periods),
            "always_benchmark": _metrics(pred["benchmark_return"], protocol.annual_periods),
            "hierarchical_triple_cost": _metrics(pd.Series(triple_cost_return, index=pred.index), protocol.annual_periods),
            "switches": int(pred["hierarchical_switched"].sum()),
            "stock_periods": int(pred["hierarchical_position"].eq("stock").sum()),
            "mean_period_excess_net": float(pred["hierarchical_excess_net"].mean()),
            "block_bootstrap_one_sided_pvalue": _block_bootstrap_pvalue(
                pred["hierarchical_excess_net"], protocol
            ),
            "triple_cost_mean_period_excess": float(triple_cost_excess.mean()),
            "triple_cost_block_bootstrap_one_sided_pvalue": _block_bootstrap_pvalue(
                pd.Series(triple_cost_excess, index=pred.index), protocol
            ),
        },
        "subperiods": subperiods,
        "correction": {
            "mean_weight": float(pred["correction_weight"].mean()),
            "min_weight": float(pred["correction_weight"].min()),
            "max_weight": float(pred["correction_weight"].max()),
            "mean_absolute_raw_correction": float(pred["raw_target_correction"].abs().mean()),
        },
    }
    return report, pred, common_coefs, correction_coefs


def robustness(protocol: PanelProtocol) -> dict:
    offset_rows = []
    for offset in range(protocol.sampling_trading_days):
        candidate = replace(protocol, sampling_offset=offset)
        panel = build_panel(candidate)
        report, _, _, _ = evaluate(panel, candidate)
        offset_rows.append(
            {
                "sampling_offset": offset,
                "oos_periods": report["data"]["oos_non_overlapping_periods"],
                "spearman": report["predictive"]["hierarchical"]["spearman"],
                "direction_accuracy": report["predictive"]["hierarchical"]["direction_accuracy"],
                "strategy_cagr": report["performance"]["hierarchical"]["cagr"],
                "max_drawdown": report["performance"]["hierarchical"]["max_drawdown"],
                "mean_period_excess_net": report["performance"]["mean_period_excess_net"],
                "bootstrap_pvalue": report["performance"]["block_bootstrap_one_sided_pvalue"],
            }
        )

    primary_panel = build_panel(protocol)
    leave_one_out = []
    for peer in UNIVERSE:
        if peer == TARGET:
            continue
        report, _, _, _ = evaluate(primary_panel, protocol, excluded_peer=peer)
        leave_one_out.append(
            {
                "excluded_peer": peer,
                "name": UNIVERSE[peer],
                "spearman": report["predictive"]["hierarchical"]["spearman"],
                "strategy_cagr": report["performance"]["hierarchical"]["cagr"],
                "mean_period_excess_net": report["performance"]["mean_period_excess_net"],
            }
        )
    return {"sampling_offsets": offset_rows, "leave_one_peer_out": leave_one_out}


def deployment_gate(report: dict) -> dict:
    """Apply an intentionally conservative, machine-readable research gate.

    A model is not allowed to pass on return alone. It must show predictive
    validity, positive net excess return, subperiod stability, and robustness
    to the arbitrary weekly sampling origin and peer composition.
    """
    hierarchical = report["predictive"]["hierarchical"]
    performance = report["performance"]
    second_half = report["subperiods"]["second_half"]
    robustness_report = report.get("robustness")

    checks = {
        "primary_spearman_at_least_0_05": hierarchical["spearman"] >= 0.05,
        "direction_accuracy_at_least_52pct": hierarchical["direction_accuracy"] >= 0.52,
        "net_excess_return_positive": performance["mean_period_excess_net"] > 0.0,
        "bootstrap_pvalue_at_most_10pct": performance[
            "block_bootstrap_one_sided_pvalue"
        ] <= 0.10,
        "second_half_spearman_positive": second_half["prediction_spearman"] > 0.0,
        "second_half_net_excess_positive": second_half[
            "mean_hierarchical_excess_net"
        ] > 0.0,
        "robustness_completed": robustness_report is not None,
    }

    details: dict[str, int] = {}
    if robustness_report is not None:
        offsets = robustness_report["sampling_offsets"]
        leave_one_out = robustness_report["leave_one_peer_out"]
        positive_offset_spearman = sum(row["spearman"] > 0 for row in offsets)
        positive_offset_excess = sum(row["mean_period_excess_net"] > 0 for row in offsets)
        positive_loo_spearman = sum(row["spearman"] > 0 for row in leave_one_out)
        details = {
            "positive_sampling_offset_spearman": positive_offset_spearman,
            "positive_sampling_offset_excess": positive_offset_excess,
            "positive_leave_one_out_spearman": positive_loo_spearman,
        }
        checks.update(
            {
                "sampling_spearman_positive_in_4_of_5": positive_offset_spearman >= 4,
                "sampling_excess_positive_in_4_of_5": positive_offset_excess >= 4,
                "leave_one_out_spearman_positive_in_7_of_9": positive_loo_spearman >= 7,
            }
        )

    failed = [name for name, passed in checks.items() if not passed]
    return {
        "deploy": not failed,
        "verdict": "pass" if not failed else "reject",
        "checks": checks,
        "details": details,
        "failed_checks": failed,
    }


def save_results(
    report: dict,
    predictions: pd.DataFrame,
    common_coefficients: pd.DataFrame,
    correction_coefficients: pd.DataFrame,
    output: Path,
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    predictions.to_csv(output / "predictions.csv", encoding="utf-8-sig")
    common_coefficients.to_csv(output / "common_coefficients.csv", encoding="utf-8-sig")
    correction_coefficients.to_csv(output / "correction_coefficients.csv", encoding="utf-8-sig")


def main() -> int:
    parser = argparse.ArgumentParser(description="Game-industry hierarchical factor diagnostic")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--skip-robustness", action="store_true")
    args = parser.parse_args()
    protocol = PanelProtocol()
    panel = build_panel(protocol)
    report, predictions, common_coefs, correction_coefs = evaluate(panel, protocol)
    if not args.skip_robustness:
        report["robustness"] = robustness(protocol)
    report["deployment_decision"] = deployment_gate(report)
    save_results(report, predictions, common_coefs, correction_coefs, args.output)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
