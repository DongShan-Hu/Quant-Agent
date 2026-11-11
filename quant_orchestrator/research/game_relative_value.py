"""Cross-sectional game-stock relative-value diagnostic for SZ002555.

The public layer learns only from peers: which current cross-sectional ranks
precede a stock outperforming the other game stocks over the next five trading
days. SZ002555 is excluded from public fitting, then receives a strongly shrunk
correction learned from its own past relative-return residuals. The resulting
relative-alpha score is used only to choose between SZ002555 and the benchmark.

Labels are non-overlapping and walk-forward training uses only outcomes whose
exit date is already known at the signal date. This code cannot place orders.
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


RANK_BASES = (
    "excess_return_5d",
    "excess_momentum_20d",
    "trend_gap_60d",
    "volatility_ratio_20d",
    "volume_ratio_5_20d",
)
PUBLIC_FEATURES = tuple(f"peer_relative_rank_{name}" for name in RANK_BASES)
CORRECTION_FEATURES = (
    "target_relative_excess_return_5d",
    "earnings_yield",
    "book_to_price",
)
DEFAULT_OUTPUT = ROOT / "reports" / "game_relative_value" / TARGET


@dataclass(frozen=True)
class RelativeValueProtocol:
    data_start: str = "2024-04-01"
    analysis_start: str = "2024-08-01"
    oos_start: str = "2025-08-01"
    sampling_trading_days: int = 5
    sampling_offset: int = 0
    min_public_train_rows: int = 300
    min_target_train_periods: int = 40
    public_ridge_alpha: float = 20.0
    correction_ridge_alpha: float = 50.0
    correction_prior_periods: int = 104
    annual_periods: int = 52
    switch_band: float = 0.003
    switch_cost: float = 0.003
    bootstrap_samples: int = 5_000
    bootstrap_block_periods: int = 4
    random_seed: int = 37


def build_relative_panel(
    panel: pd.DataFrame,
    excluded_peer: str | None = None,
) -> pd.DataFrame:
    if excluded_peer == TARGET:
        raise ValueError("the target is never part of public relative-value fitting")
    if excluded_peer is not None and excluded_peer not in UNIVERSE:
        raise ValueError(f"unknown excluded peer: {excluded_peer}")

    symbols = panel.index.get_level_values("symbol")
    public_mask = symbols != TARGET
    if excluded_peer is not None:
        public_mask &= symbols != excluded_peer
    peers = panel.loc[public_mask].copy()
    target = panel.xs(TARGET, level="symbol").copy()

    keep = peers.copy()
    keep["role"] = "peer"
    target_rows = target.copy()
    target_rows["symbol"] = TARGET
    target_rows = target_rows.set_index("symbol", append=True)
    target_rows.index.names = ["signal_date", "symbol"]
    target_rows["role"] = "target"
    result = pd.concat([keep, target_rows]).sort_index()

    for base, rank_name in zip(RANK_BASES, PUBLIC_FEATURES, strict=True):
        peer_values = peers[base]
        peer_rank = peer_values.groupby(level="signal_date").rank(
            method="average", pct=True
        ) - 0.5
        result[rank_name] = np.nan
        result.loc[peer_rank.index, rank_name] = peer_rank

        target_ranks = []
        for signal_date, value in target[base].items():
            values = peers.xs(signal_date, level="signal_date")[base]
            percentile = float((values < value).mean() + 0.5 * (values == value).mean())
            target_ranks.append(percentile - 0.5)
        target_index = pd.MultiIndex.from_arrays(
            [target.index, np.repeat(TARGET, len(target))],
            names=["signal_date", "symbol"],
        )
        result.loc[target_index, rank_name] = target_ranks

    peer_forward = peers["target_excess_return"]
    peer_group = peer_forward.groupby(level="signal_date")
    peer_sum = peer_group.transform("sum")
    peer_count = peer_group.transform("count")
    peer_relative_forward = peer_forward - (peer_sum - peer_forward) / (peer_count - 1)
    result["relative_forward_return"] = np.nan
    result.loc[peer_relative_forward.index, "relative_forward_return"] = peer_relative_forward

    industry_forward = peer_group.mean()
    target_relative_forward = target["target_excess_return"] - industry_forward
    result.loc[target_index, "relative_forward_return"] = target_relative_forward.to_numpy()
    result["industry_excess_return"] = result.index.get_level_values("signal_date").map(
        industry_forward
    )

    current_peer_excess = peers["excess_return_5d"].groupby(level="signal_date").mean()
    target_relative_current = target["excess_return_5d"] - current_peer_excess
    result["target_relative_excess_return_5d"] = np.nan
    result.loc[target_index, "target_relative_excess_return_5d"] = (
        target_relative_current.to_numpy()
    )
    result["peer_count"] = int(len(UNIVERSE) - 1 - (excluded_peer is not None))
    return result


def walk_forward(
    relative_panel: pd.DataFrame,
    protocol: RelativeValueProtocol = RelativeValueProtocol(),
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    target = relative_panel.xs(TARGET, level="symbol").dropna(
        subset=[
            *PUBLIC_FEATURES,
            *CORRECTION_FEATURES,
            "relative_forward_return",
            "target_excess_return",
            "exit_date",
        ]
    )
    tests = target.loc[target.index >= protocol.oos_start]
    predictions: list[dict] = []
    public_coefficients: list[dict] = []
    correction_coefficients: list[dict] = []

    for signal_date, test in tests.iterrows():
        known = relative_panel.loc[relative_panel["exit_date"] <= signal_date]
        public_train = known.loc[
            known["role"].eq("peer")
        ].dropna(subset=[*PUBLIC_FEATURES, "relative_forward_return"])
        target_train = known.loc[
            known["role"].eq("target")
        ].dropna(
            subset=[
                *PUBLIC_FEATURES,
                *CORRECTION_FEATURES,
                "relative_forward_return",
            ]
        )
        if len(public_train) < protocol.min_public_train_rows:
            continue
        if len(target_train) < protocol.min_target_train_periods:
            continue

        public_models = _fit_ridge(
            public_train.loc[:, PUBLIC_FEATURES],
            public_train["relative_forward_return"],
            protocol.public_ridge_alpha,
        )
        public_prediction = float(
            _predict(public_models, test.loc[list(PUBLIC_FEATURES)].to_frame().T)[0]
        )
        target_public_predictions = _predict(
            public_models, target_train.loc[:, PUBLIC_FEATURES]
        )
        residual = target_train["relative_forward_return"] - target_public_predictions
        correction_models = _fit_ridge(
            target_train.loc[:, CORRECTION_FEATURES],
            residual,
            protocol.correction_ridge_alpha,
        )
        raw_correction = float(
            _predict(correction_models, test.loc[list(CORRECTION_FEATURES)].to_frame().T)[0]
        )
        weight = correction_weight(len(target_train), protocol.correction_prior_periods)
        prediction = public_prediction + weight * raw_correction

        predictions.append(
            {
                "signal_date": signal_date,
                "entry_date": test["entry_date"],
                "exit_date": test["exit_date"],
                "public_train_rows": len(public_train),
                "target_train_periods": len(target_train),
                "peer_count": int(test["peer_count"]),
                "public_prediction": public_prediction,
                "raw_target_correction": raw_correction,
                "correction_weight": weight,
                "prediction": prediction,
                "actual_relative_return": float(test["relative_forward_return"]),
                "actual_industry_excess_return": float(test["industry_excess_return"]),
                "actual_excess_return": float(test["target_excess_return"]),
                "stock_return": float(test["stock_return"]),
                "benchmark_return": float(test["benchmark_return"]),
            }
        )
        public_coefficients.append(
            {
                "signal_date": signal_date,
                **dict(zip(PUBLIC_FEATURES, public_models[2].coef_, strict=True)),
            }
        )
        correction_coefficients.append(
            {
                "signal_date": signal_date,
                **dict(zip(CORRECTION_FEATURES, correction_models[2].coef_, strict=True)),
            }
        )

    if not predictions:
        raise ValueError("relative-value walk-forward produced no out-of-sample predictions")
    return (
        pd.DataFrame(predictions).set_index("signal_date"),
        pd.DataFrame(public_coefficients).set_index("signal_date"),
        pd.DataFrame(correction_coefficients).set_index("signal_date"),
    )


def _strategy_columns(
    pred: pd.DataFrame,
    prediction_col: str,
    prefix: str,
    protocol: RelativeValueProtocol,
) -> None:
    pred[f"{prefix}_position"] = _positions(pred[prediction_col], protocol.switch_band)
    pred[f"{prefix}_switched"] = pred[f"{prefix}_position"].ne(
        pred[f"{prefix}_position"].shift(fill_value="benchmark")
    )
    gross = np.where(
        pred[f"{prefix}_position"].eq("stock"),
        pred["stock_return"],
        pred["benchmark_return"],
    )
    pred[f"{prefix}_return_net"] = (
        gross - pred[f"{prefix}_switched"].astype(float) * protocol.switch_cost
    )
    pred[f"{prefix}_excess_net"] = pred[f"{prefix}_return_net"] - pred["benchmark_return"]


def _predictive(prediction: pd.Series, actual: pd.Series) -> dict:
    pearson = stats.pearsonr(prediction, actual)
    spearman = stats.spearmanr(prediction, actual)
    return {
        "pearson": float(pearson.statistic),
        "pearson_pvalue": float(pearson.pvalue),
        "spearman": float(spearman.statistic),
        "spearman_pvalue": float(spearman.pvalue),
        "direction_accuracy": float((np.sign(prediction) == np.sign(actual)).mean()),
    }


def evaluate(
    relative_panel: pd.DataFrame,
    protocol: RelativeValueProtocol = RelativeValueProtocol(),
    excluded_peer: str | None = None,
) -> tuple[dict, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    pred, public_coefs, correction_coefs = walk_forward(relative_panel, protocol)
    _strategy_columns(pred, "prediction", "hierarchical", protocol)
    _strategy_columns(pred, "public_prediction", "public_only", protocol)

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

    predictive = {
        "hierarchical_relative": _predictive(pred["prediction"], pred["actual_relative_return"]),
        "public_only_relative": _predictive(
            pred["public_prediction"], pred["actual_relative_return"]
        ),
        "hierarchical_absolute": _predictive(pred["prediction"], pred["actual_excess_return"]),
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
            "relative_prediction_spearman": float(
                stats.spearmanr(part["prediction"], part["actual_relative_return"]).statistic
            ),
            "mean_hierarchical_excess_net": float(part["hierarchical_excess_net"].mean()),
        }

    relative_absolute = stats.pearsonr(
        pred["actual_relative_return"], pred["actual_excess_return"]
    )
    report = {
        "status": "research_only",
        "target": TARGET,
        "universe": UNIVERSE,
        "universe_source": UNIVERSE_SOURCE,
        "excluded_peer": excluded_peer,
        "protocol": asdict(protocol),
        "features": {
            "public_relative_value": list(PUBLIC_FEATURES),
            "target_correction": list(CORRECTION_FEATURES),
        },
        "data": {
            "panel_rows": int(len(relative_panel)),
            "peer_count": int(pred["peer_count"].iloc[0]),
            "oos_start": str(pred.index.min().date()),
            "oos_end": str(pred.index.max().date()),
            "oos_non_overlapping_periods": int(len(pred)),
        },
        "predictive": predictive,
        "performance": {
            "hierarchical": _metrics(pred["hierarchical_return_net"], protocol.annual_periods),
            "public_only": _metrics(pred["public_only_return_net"], protocol.annual_periods),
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
            "actual_relative_absolute_pearson": float(relative_absolute.statistic),
            "actual_relative_absolute_pvalue": float(relative_absolute.pvalue),
            "incremental_relative_spearman": (
                predictive["hierarchical_relative"]["spearman"]
                - predictive["public_only_relative"]["spearman"]
            ),
            "mean_correction_weight": float(pred["correction_weight"].mean()),
        },
        "subperiods": subperiods,
    }
    return report, pred, public_coefs, correction_coefs


def robustness(protocol: RelativeValueProtocol) -> dict:
    offset_rows = []
    for offset in range(protocol.sampling_trading_days):
        candidate = replace(protocol, sampling_offset=offset)
        panel = build_relative_panel(build_panel(candidate))
        report, _, _, _ = evaluate(panel, candidate)
        offset_rows.append(
            {
                "sampling_offset": offset,
                "relative_spearman": report["predictive"]["hierarchical_relative"][
                    "spearman"
                ],
                "absolute_spearman": report["predictive"]["hierarchical_absolute"][
                    "spearman"
                ],
                "direction_accuracy": report["predictive"]["hierarchical_relative"][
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
        relative_panel = build_relative_panel(panel, excluded_peer=peer)
        report, _, _, _ = evaluate(relative_panel, protocol, excluded_peer=peer)
        leave_one_out.append(
            {
                "excluded_peer": peer,
                "name": name,
                "relative_spearman": report["predictive"]["hierarchical_relative"][
                    "spearman"
                ],
                "strategy_cagr": report["performance"]["hierarchical"]["cagr"],
                "mean_period_excess_net": report["performance"]["mean_period_excess_net"],
            }
        )
    return {"sampling_offsets": offset_rows, "leave_one_peer_out": leave_one_out}


def deployment_gate(report: dict) -> dict:
    relative = report["predictive"]["hierarchical_relative"]
    performance = report["performance"]
    second_half = report["subperiods"]["second_half"]
    robustness_report = report.get("robustness")
    checks = {
        "relative_spearman_at_least_0_05": relative["spearman"] >= 0.05,
        "relative_spearman_pvalue_at_most_10pct": relative["spearman_pvalue"] <= 0.10,
        "relative_direction_accuracy_at_least_52pct": relative["direction_accuracy"] >= 0.52,
        "net_excess_return_positive": performance["mean_period_excess_net"] > 0,
        "bootstrap_pvalue_at_most_10pct": performance[
            "block_bootstrap_one_sided_pvalue"
        ] <= 0.10,
        "second_half_relative_spearman_positive": second_half[
            "relative_prediction_spearman"
        ] > 0,
        "second_half_net_excess_positive": second_half[
            "mean_hierarchical_excess_net"
        ] > 0,
        "target_correction_not_harmful": report["decomposition"][
            "incremental_relative_spearman"
        ] >= 0,
        "robustness_completed": robustness_report is not None,
    }
    details: dict[str, int] = {}
    if robustness_report is not None:
        offsets = robustness_report["sampling_offsets"]
        leave_one_out = robustness_report["leave_one_peer_out"]
        positive_offsets = sum(row["relative_spearman"] > 0 for row in offsets)
        positive_loo = sum(row["relative_spearman"] > 0 for row in leave_one_out)
        details = {
            "positive_relative_sampling_offsets": positive_offsets,
            "positive_relative_leave_one_out": positive_loo,
        }
        checks.update(
            {
                "relative_spearman_positive_in_4_of_5_offsets": positive_offsets >= 4,
                "relative_spearman_positive_in_7_of_9_leave_one_out": positive_loo >= 7,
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
    public_coefficients: pd.DataFrame,
    correction_coefficients: pd.DataFrame,
    output: Path,
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    predictions.to_csv(output / "predictions.csv", encoding="utf-8-sig")
    public_coefficients.to_csv(output / "public_coefficients.csv", encoding="utf-8-sig")
    correction_coefficients.to_csv(output / "correction_coefficients.csv", encoding="utf-8-sig")


def main() -> int:
    parser = argparse.ArgumentParser(description="Game-stock relative value for SZ002555")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--skip-robustness", action="store_true")
    args = parser.parse_args()

    protocol = RelativeValueProtocol()
    relative_panel = build_relative_panel(build_panel(protocol))
    report, predictions, public_coefs, correction_coefs = evaluate(relative_panel, protocol)
    if not args.skip_robustness:
        report["robustness"] = robustness(protocol)
    report["deployment_decision"] = deployment_gate(report)
    save_results(report, predictions, public_coefs, correction_coefs, args.output)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
