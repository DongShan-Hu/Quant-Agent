"""Game-industry state model with an SZ002555-specific residual layer.

The public layer never sees SZ002555's outcome. It predicts the next
non-overlapping five-trading-day equal-weight excess return of the peer basket.
The target layer then maps that forecast through a strongly shrunk historical
industry beta and learns a strongly shrunk correction to SZ002555's residual.

All training labels must have an exit date no later than the signal date. This
module is a research diagnostic and cannot place orders.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from .game_panel_factor import (
    TARGET,
    UNIVERSE,
    UNIVERSE_SOURCE,
    _fit_ridge,
    _predict,
    build_panel,
    correction_weight,
)
from .single_stock_factor import ROOT, _block_bootstrap_pvalue, _metrics, _positions


INDUSTRY_FEATURES = (
    "peer_mean_excess_return_5d",
    "peer_mean_excess_momentum_20d",
    "peer_positive_breadth_5d",
    "peer_trend_breadth_60d",
    "peer_mean_volatility_ratio_20d",
    "peer_mean_volume_ratio_5_20d",
    "peer_momentum_dispersion_20d",
    "benchmark_momentum_60d",
)
RESIDUAL_FEATURES = (
    "target_relative_excess_return_5d",
    "target_relative_momentum_20d",
    "target_relative_trend_gap_60d",
    "earnings_yield",
    "book_to_price",
)

DEFAULT_OUTPUT = ROOT / "reports" / "game_industry_state" / TARGET


@dataclass(frozen=True)
class IndustryStateProtocol:
    data_start: str = "2024-04-01"
    analysis_start: str = "2024-08-01"
    oos_start: str = "2025-08-01"
    sampling_trading_days: int = 5
    sampling_offset: int = 0
    min_public_train_periods: int = 40
    public_ridge_alpha: float = 15.0
    beta_prior_periods: int = 52
    alpha_prior_periods: int = 104
    residual_ridge_alpha: float = 50.0
    residual_prior_periods: int = 104
    beta_floor: float = 0.25
    beta_ceiling: float = 2.50
    annual_periods: int = 52
    switch_band: float = 0.003
    switch_cost: float = 0.003
    bootstrap_samples: int = 5_000
    bootstrap_block_periods: int = 4
    random_seed: int = 37


def _safe_correlation(function, x: pd.Series, y: pd.Series) -> tuple[float, float]:
    result = function(x, y)
    return float(result.statistic), float(result.pvalue)


def build_industry_dataset(
    panel: pd.DataFrame,
    excluded_peer: str | None = None,
) -> pd.DataFrame:
    if excluded_peer == TARGET:
        raise ValueError("the target is never part of the public peer basket")
    symbols = panel.index.get_level_values("symbol")
    peer_mask = symbols != TARGET
    if excluded_peer is not None:
        if excluded_peer not in UNIVERSE:
            raise ValueError(f"unknown excluded peer: {excluded_peer}")
        peer_mask &= symbols != excluded_peer
    peers = panel.loc[peer_mask].copy()
    target = panel.xs(TARGET, level="symbol").copy()
    grouped = peers.groupby(level="signal_date")

    industry = pd.DataFrame(index=target.index)
    industry["peer_mean_excess_return_5d"] = grouped["excess_return_5d"].mean()
    industry["peer_mean_excess_momentum_20d"] = grouped["excess_momentum_20d"].mean()
    industry["peer_positive_breadth_5d"] = grouped["excess_return_5d"].apply(
        lambda values: float((values > 0).mean() - 0.5)
    )
    industry["peer_trend_breadth_60d"] = grouped["trend_gap_60d"].apply(
        lambda values: float((values > 0).mean() - 0.5)
    )
    industry["peer_mean_volatility_ratio_20d"] = grouped["volatility_ratio_20d"].mean()
    industry["peer_mean_volume_ratio_5_20d"] = grouped["volume_ratio_5_20d"].mean()
    industry["peer_momentum_dispersion_20d"] = grouped["excess_momentum_20d"].std(ddof=0)
    industry["benchmark_momentum_60d"] = grouped["benchmark_momentum_60d"].mean()
    industry["industry_excess_return"] = grouped["target_excess_return"].mean()

    industry["target_relative_excess_return_5d"] = (
        target["excess_return_5d"] - industry["peer_mean_excess_return_5d"]
    )
    industry["target_relative_momentum_20d"] = (
        target["excess_momentum_20d"] - industry["peer_mean_excess_momentum_20d"]
    )
    peer_trend = grouped["trend_gap_60d"].mean()
    industry["target_relative_trend_gap_60d"] = target["trend_gap_60d"] - peer_trend
    industry["earnings_yield"] = target["earnings_yield"]
    industry["book_to_price"] = target["book_to_price"]

    for name in (
        "entry_date",
        "exit_date",
        "stock_return",
        "benchmark_return",
        "target_excess_return",
    ):
        industry[name] = target[name]
    industry["peer_count"] = int(len(UNIVERSE) - 1 - (excluded_peer is not None))
    return industry


def _target_exposure(
    industry_return: pd.Series,
    target_return: pd.Series,
    protocol: IndustryStateProtocol,
) -> tuple[float, float, float, float]:
    n = len(industry_return)
    industry_variance = float(industry_return.var(ddof=0))
    if not np.isfinite(industry_variance) or industry_variance <= 1e-12:
        raw_beta = 1.0
    else:
        raw_beta = float(
            np.cov(industry_return.to_numpy(float), target_return.to_numpy(float), ddof=0)[0, 1]
            / industry_variance
        )
    raw_beta = float(np.clip(raw_beta, protocol.beta_floor, protocol.beta_ceiling))
    beta_weight = correction_weight(n, protocol.beta_prior_periods)
    beta = 1.0 + beta_weight * (raw_beta - 1.0)

    raw_alpha = float((target_return - beta * industry_return).mean())
    alpha_weight = correction_weight(n, protocol.alpha_prior_periods)
    alpha = alpha_weight * raw_alpha
    return alpha, beta, alpha_weight, beta_weight


def walk_forward(
    dataset: pd.DataFrame,
    protocol: IndustryStateProtocol = IndustryStateProtocol(),
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    required = [
        *INDUSTRY_FEATURES,
        *RESIDUAL_FEATURES,
        "industry_excess_return",
        "target_excess_return",
        "exit_date",
    ]
    labeled = dataset.dropna(subset=required)
    tests = labeled.loc[labeled.index >= protocol.oos_start]
    predictions: list[dict] = []
    industry_coefficients: list[dict] = []
    residual_coefficients: list[dict] = []

    for signal_date, test in tests.iterrows():
        train = labeled.loc[labeled["exit_date"] <= signal_date]
        if len(train) < protocol.min_public_train_periods:
            continue

        public_models = _fit_ridge(
            train.loc[:, INDUSTRY_FEATURES],
            train["industry_excess_return"],
            protocol.public_ridge_alpha,
        )
        industry_prediction = float(
            _predict(public_models, test.loc[list(INDUSTRY_FEATURES)].to_frame().T)[0]
        )

        alpha, beta, alpha_weight, beta_weight = _target_exposure(
            train["industry_excess_return"], train["target_excess_return"], protocol
        )
        residual = train["target_excess_return"] - (
            alpha + beta * train["industry_excess_return"]
        )
        residual_models = _fit_ridge(
            train.loc[:, RESIDUAL_FEATURES], residual, protocol.residual_ridge_alpha
        )
        raw_residual_prediction = float(
            _predict(residual_models, test.loc[list(RESIDUAL_FEATURES)].to_frame().T)[0]
        )
        residual_weight = correction_weight(len(train), protocol.residual_prior_periods)
        industry_component_prediction = alpha + beta * industry_prediction
        prediction = industry_component_prediction + residual_weight * raw_residual_prediction

        predictions.append(
            {
                "signal_date": signal_date,
                "entry_date": test["entry_date"],
                "exit_date": test["exit_date"],
                "train_periods": len(train),
                "peer_count": int(test["peer_count"]),
                "industry_prediction": industry_prediction,
                "industry_component_prediction": industry_component_prediction,
                "raw_residual_prediction": raw_residual_prediction,
                "residual_weight": residual_weight,
                "alpha": alpha,
                "alpha_weight": alpha_weight,
                "beta": beta,
                "beta_weight": beta_weight,
                "prediction": prediction,
                "actual_industry_excess_return": float(test["industry_excess_return"]),
                "actual_excess_return": float(test["target_excess_return"]),
                "stock_return": float(test["stock_return"]),
                "benchmark_return": float(test["benchmark_return"]),
            }
        )
        industry_coefficients.append(
            {
                "signal_date": signal_date,
                **dict(zip(INDUSTRY_FEATURES, public_models[2].coef_, strict=True)),
            }
        )
        residual_coefficients.append(
            {
                "signal_date": signal_date,
                **dict(zip(RESIDUAL_FEATURES, residual_models[2].coef_, strict=True)),
            }
        )

    if not predictions:
        raise ValueError("industry-state walk-forward produced no out-of-sample predictions")
    return (
        pd.DataFrame(predictions).set_index("signal_date"),
        pd.DataFrame(industry_coefficients).set_index("signal_date"),
        pd.DataFrame(residual_coefficients).set_index("signal_date"),
    )


def _strategy_columns(
    pred: pd.DataFrame,
    prediction_col: str,
    prefix: str,
    protocol: IndustryStateProtocol,
) -> None:
    position_col = f"{prefix}_position"
    switched_col = f"{prefix}_switched"
    return_col = f"{prefix}_return_net"
    excess_col = f"{prefix}_excess_net"
    pred[position_col] = _positions(pred[prediction_col], protocol.switch_band)
    pred[switched_col] = pred[position_col].ne(
        pred[position_col].shift(fill_value="benchmark")
    )
    gross = np.where(
        pred[position_col].eq("stock"), pred["stock_return"], pred["benchmark_return"]
    )
    pred[return_col] = gross - pred[switched_col].astype(float) * protocol.switch_cost
    pred[excess_col] = pred[return_col] - pred["benchmark_return"]


def evaluate(
    dataset: pd.DataFrame,
    protocol: IndustryStateProtocol = IndustryStateProtocol(),
    excluded_peer: str | None = None,
) -> tuple[dict, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    pred, industry_coefs, residual_coefs = walk_forward(dataset, protocol)
    _strategy_columns(pred, "prediction", "hierarchical", protocol)
    _strategy_columns(pred, "industry_component_prediction", "industry_only", protocol)

    triple_cost_return = (
        np.where(
            pred["hierarchical_position"].eq("stock"),
            pred["stock_return"],
            pred["benchmark_return"],
        )
        - pred["hierarchical_switched"].astype(float) * protocol.switch_cost * 3.0
    )
    triple_cost_excess = pd.Series(
        triple_cost_return - pred["benchmark_return"], index=pred.index
    )

    predictive: dict[str, dict] = {}
    for label, prediction, actual in (
        ("industry_state", "industry_prediction", "actual_industry_excess_return"),
        ("target_hierarchical", "prediction", "actual_excess_return"),
        ("target_industry_only", "industry_component_prediction", "actual_excess_return"),
    ):
        pearson, pearson_pvalue = _safe_correlation(stats.pearsonr, pred[prediction], pred[actual])
        spearman, spearman_pvalue = _safe_correlation(
            stats.spearmanr, pred[prediction], pred[actual]
        )
        predictive[label] = {
            "pearson": pearson,
            "pearson_pvalue": pearson_pvalue,
            "spearman": spearman,
            "spearman_pvalue": spearman_pvalue,
            "direction_accuracy": float(
                (np.sign(pred[prediction]) == np.sign(pred[actual])).mean()
            ),
        }

    midpoint = pred.index[len(pred) // 2]
    subperiods = {}
    for label, mask in (
        ("first_half", pred.index < midpoint),
        ("second_half", pred.index >= midpoint),
    ):
        part = pred.loc[mask]
        subperiods[label] = {
            "periods": int(len(part)),
            "mean_hierarchical_excess_net": float(part["hierarchical_excess_net"].mean()),
            "target_prediction_spearman": float(
                stats.spearmanr(part["prediction"], part["actual_excess_return"]).statistic
            ),
            "industry_prediction_spearman": float(
                stats.spearmanr(
                    part["industry_prediction"], part["actual_industry_excess_return"]
                ).statistic
            ),
        }

    actual_industry_target_corr, actual_industry_target_pvalue = _safe_correlation(
        stats.pearsonr,
        pred["actual_industry_excess_return"],
        pred["actual_excess_return"],
    )
    report = {
        "status": "research_only",
        "target": TARGET,
        "universe": UNIVERSE,
        "universe_source": UNIVERSE_SOURCE,
        "excluded_peer": excluded_peer,
        "protocol": asdict(protocol),
        "features": {
            "industry_state": list(INDUSTRY_FEATURES),
            "target_residual": list(RESIDUAL_FEATURES),
        },
        "data": {
            "dataset_rows": int(len(dataset)),
            "peer_count": int(pred["peer_count"].iloc[0]),
            "oos_start": str(pred.index.min().date()),
            "oos_end": str(pred.index.max().date()),
            "oos_non_overlapping_periods": int(len(pred)),
        },
        "predictive": predictive,
        "performance": {
            "hierarchical": _metrics(pred["hierarchical_return_net"], protocol.annual_periods),
            "industry_only": _metrics(pred["industry_only_return_net"], protocol.annual_periods),
            "always_stock": _metrics(pred["stock_return"], protocol.annual_periods),
            "always_benchmark": _metrics(pred["benchmark_return"], protocol.annual_periods),
            "hierarchical_triple_cost": _metrics(
                pd.Series(triple_cost_return, index=pred.index), protocol.annual_periods
            ),
            "switches": int(pred["hierarchical_switched"].sum()),
            "stock_periods": int(pred["hierarchical_position"].eq("stock").sum()),
            "mean_period_excess_net": float(pred["hierarchical_excess_net"].mean()),
            "block_bootstrap_one_sided_pvalue": _block_bootstrap_pvalue(
                pred["hierarchical_excess_net"], protocol
            ),
            "triple_cost_mean_period_excess": float(triple_cost_excess.mean()),
            "triple_cost_block_bootstrap_one_sided_pvalue": _block_bootstrap_pvalue(
                triple_cost_excess, protocol
            ),
        },
        "decomposition": {
            "actual_industry_target_pearson": actual_industry_target_corr,
            "actual_industry_target_pvalue": actual_industry_target_pvalue,
            "mean_beta": float(pred["beta"].mean()),
            "min_beta": float(pred["beta"].min()),
            "max_beta": float(pred["beta"].max()),
            "mean_residual_weight": float(pred["residual_weight"].mean()),
            "incremental_target_spearman": (
                predictive["target_hierarchical"]["spearman"]
                - predictive["target_industry_only"]["spearman"]
            ),
        },
        "subperiods": subperiods,
    }
    return report, pred, industry_coefs, residual_coefs


def robustness(protocol: IndustryStateProtocol) -> dict:
    offsets = []
    for offset in range(protocol.sampling_trading_days):
        candidate = replace(protocol, sampling_offset=offset)
        panel = build_panel(candidate)
        dataset = build_industry_dataset(panel)
        report, _, _, _ = evaluate(dataset, candidate)
        offsets.append(
            {
                "sampling_offset": offset,
                "oos_periods": report["data"]["oos_non_overlapping_periods"],
                "industry_spearman": report["predictive"]["industry_state"]["spearman"],
                "target_spearman": report["predictive"]["target_hierarchical"]["spearman"],
                "direction_accuracy": report["predictive"]["target_hierarchical"][
                    "direction_accuracy"
                ],
                "strategy_cagr": report["performance"]["hierarchical"]["cagr"],
                "mean_period_excess_net": report["performance"]["mean_period_excess_net"],
                "bootstrap_pvalue": report["performance"][
                    "block_bootstrap_one_sided_pvalue"
                ],
            }
        )

    panel = build_panel(protocol)
    leave_one_out = []
    for peer, name in UNIVERSE.items():
        if peer == TARGET:
            continue
        dataset = build_industry_dataset(panel, excluded_peer=peer)
        report, _, _, _ = evaluate(dataset, protocol, excluded_peer=peer)
        leave_one_out.append(
            {
                "excluded_peer": peer,
                "name": name,
                "industry_spearman": report["predictive"]["industry_state"]["spearman"],
                "target_spearman": report["predictive"]["target_hierarchical"]["spearman"],
                "strategy_cagr": report["performance"]["hierarchical"]["cagr"],
                "mean_period_excess_net": report["performance"]["mean_period_excess_net"],
            }
        )
    return {"sampling_offsets": offsets, "leave_one_peer_out": leave_one_out}


def deployment_gate(report: dict) -> dict:
    public = report["predictive"]["industry_state"]
    target = report["predictive"]["target_hierarchical"]
    performance = report["performance"]
    second_half = report["subperiods"]["second_half"]
    robustness_report = report.get("robustness")
    checks = {
        "industry_spearman_at_least_0_05": public["spearman"] >= 0.05,
        "industry_spearman_pvalue_at_most_10pct": public["spearman_pvalue"] <= 0.10,
        "target_spearman_at_least_0_05": target["spearman"] >= 0.05,
        "target_direction_accuracy_at_least_52pct": target["direction_accuracy"] >= 0.52,
        "net_excess_return_positive": performance["mean_period_excess_net"] > 0,
        "bootstrap_pvalue_at_most_10pct": performance[
            "block_bootstrap_one_sided_pvalue"
        ] <= 0.10,
        "second_half_target_spearman_positive": second_half[
            "target_prediction_spearman"
        ] > 0,
        "second_half_net_excess_positive": second_half[
            "mean_hierarchical_excess_net"
        ] > 0,
        "residual_layer_not_harmful": report["decomposition"][
            "incremental_target_spearman"
        ] >= 0,
        "robustness_completed": robustness_report is not None,
    }
    details: dict[str, int] = {}
    if robustness_report is not None:
        offsets = robustness_report["sampling_offsets"]
        leave_one_out = robustness_report["leave_one_peer_out"]
        positive_public_offsets = sum(row["industry_spearman"] > 0 for row in offsets)
        positive_target_offsets = sum(row["target_spearman"] > 0 for row in offsets)
        positive_target_loo = sum(row["target_spearman"] > 0 for row in leave_one_out)
        details = {
            "positive_industry_sampling_offsets": positive_public_offsets,
            "positive_target_sampling_offsets": positive_target_offsets,
            "positive_target_leave_one_out": positive_target_loo,
        }
        checks.update(
            {
                "industry_spearman_positive_in_4_of_5_offsets": positive_public_offsets >= 4,
                "target_spearman_positive_in_4_of_5_offsets": positive_target_offsets >= 4,
                "target_spearman_positive_in_7_of_9_leave_one_out": positive_target_loo >= 7,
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
    industry_coefficients: pd.DataFrame,
    residual_coefficients: pd.DataFrame,
    output: Path,
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    predictions.to_csv(output / "predictions.csv", encoding="utf-8-sig")
    industry_coefficients.to_csv(output / "industry_coefficients.csv", encoding="utf-8-sig")
    residual_coefficients.to_csv(output / "residual_coefficients.csv", encoding="utf-8-sig")


def main() -> int:
    parser = argparse.ArgumentParser(description="Game-industry state diagnostic for SZ002555")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--skip-robustness", action="store_true")
    args = parser.parse_args()

    protocol = IndustryStateProtocol()
    panel = build_panel(protocol)
    dataset = build_industry_dataset(panel)
    report, predictions, industry_coefs, residual_coefs = evaluate(dataset, protocol)
    if not args.skip_robustness:
        report["robustness"] = robustness(protocol)
    report["deployment_decision"] = deployment_gate(report)
    save_results(report, predictions, industry_coefs, residual_coefs, args.output)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
