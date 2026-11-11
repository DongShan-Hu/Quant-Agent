from pathlib import Path

import numpy as np
import pandas as pd

from quant_orchestrator.research.single_stock_factor import Protocol, _positions, evaluate


def test_positions_use_a_symmetric_no_trade_band():
    predictions = pd.Series([0.002, 0.004, 0.001, -0.004, -0.001, 0.004])
    assert _positions(predictions, 0.003).tolist() == [
        "benchmark",
        "stock",
        "stock",
        "benchmark",
        "benchmark",
        "stock",
    ]


def test_walk_forward_only_trains_on_labels_known_by_signal_date():
    dates = pd.date_range("2024-01-05", periods=90, freq="W-FRI")
    frame = pd.DataFrame(index=dates)
    feature_names = (
        "excess_momentum_20d",
        "trend_gap_60d",
        "volatility_ratio_20d",
        "volume_ratio_5_20d",
        "earnings_yield",
        "book_to_price",
        "benchmark_momentum_60d",
    )
    for i, name in enumerate(feature_names):
        frame[name] = np.sin(np.arange(len(frame)) / (i + 2))
    frame["entry_date"] = frame.index + pd.Timedelta(days=1)
    frame["exit_date"] = frame["entry_date"].shift(-1)
    frame["stock_return"] = 0.01 + frame["excess_momentum_20d"] * 0.01
    frame["benchmark_return"] = 0.005
    frame["target_excess_return"] = frame["stock_return"] - frame["benchmark_return"]

    protocol = Protocol(oos_start="2024-12-01", min_train_periods=24, bootstrap_samples=50)
    _, predictions, _ = evaluate(frame, protocol)
    first = predictions.iloc[0]
    known = frame.loc[frame["exit_date"] <= predictions.index[0]]
    assert first["train_months"] == len(known)


def test_default_sample_files_exist():
    root = Path(__file__).resolve().parents[1]
    assert (root / "data" / "qlib_csv_v3" / "sz002555.csv").exists()
    assert (root / "data" / "qlib_csv_v3" / "sh000300.csv").exists()
